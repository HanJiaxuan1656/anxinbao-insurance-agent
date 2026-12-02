"""Bounded user facts with verifiable provenance and explicit correction history.

Only real user-message strings belong in ``user_messages``. The caller selects
those messages; model output may propose a quote but cannot choose its turn,
identity or status. A quote is evidence of what was said, not a clinical
assessment or permission to infer additional facts.
"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


FactField = Literal[
    "insured_person", "age", "annual_budget", "budget_scope", "health_notes",
    "occupation", "coverage_needs",
]
FactStatus = Literal["confirmed", "uncertain", "conflict", "superseded"]


class FactUpdate(BaseModel):
    """A proposed fact; provenance and correction authority are server checked."""

    model_config = ConfigDict(extra="forbid")

    subject_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    subject_label: str = Field(min_length=1, max_length=80)
    field: FactField
    value: str = Field(min_length=1, max_length=1000)
    source_quote: str = Field(
        min_length=1, max_length=2000,
        description="Exact subject-bearing substring of a real user statement; never assistant/tool text.",
    )
    supersedes: str | None = Field(default=None, min_length=1, max_length=80)
    confirmed: bool = Field(default=True, strict=True)

    @field_validator("subject_label", "value")
    @classmethod
    def trim_nonempty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("fact text must not be blank")
        return value

    @field_validator("source_quote")
    @classmethod
    def nonblank_quote(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source quote must not be blank")
        return value


class FactRecord(FactUpdate):
    fact_id: str = Field(min_length=1, max_length=80)
    source_turn: int = Field(ge=0, strict=True)
    status: FactStatus


class FactLedger(BaseModel):
    model_config = ConfigDict(extra="forbid")
    records: list[FactRecord] = Field(default_factory=list, max_length=200)


class FactConflictError(ValueError):
    """An unresolved factual conflict prevents using a confirmed value."""


_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_QUOTE_NUMBER = re.compile(
    rf"(?<![A-Za-z0-9.,])(?P<number>[+-]?{_NUMBER})\s*(?P<unit>[千万]?)(?![A-Za-z0-9.,])"
)
_AGE_WORDS = re.compile(r"年龄|年齡|age", re.IGNORECASE)
_BUDGET_WORDS = re.compile(r"预算|預算|保费|保費|budget|premium|[¥￥]", re.IGNORECASE)
_BUDGET_PERIOD = re.compile(
    r"(?P<month>每(?:个|個)?月|按月|月(?:度)?(?:预算|預算|保费|保費)|月缴|月交|monthly|per\s+month|/\s*月)"
    r"|(?P<year>每年|全年|年度|年(?:预算|預算|保费|保費)|annual(?:ly)?|yearly|per\s+year|/\s*年)",
    re.IGNORECASE,
)
_MONTHLY_SUFFIX = re.compile(r"\s*(?:元|块|塊|RMB|CNY)?\s*(?:/\s*月|per\s+month|monthly)", re.IGNORECASE)
_ASSERTION_BOUNDARY = re.compile(r"[，。!！?？;；：:\r\n]|(?<![0-9])[.,]|[.,](?![0-9])")
_EXPLICIT_BUDGET_CUE = re.compile(r"预算|預算|\bbudget\b", re.IGNORECASE)
_ROLE_ALIASES = {
    "self": ("我", "本人", "自己"),
    "mother": ("妈妈", "母亲", "母親", "我妈", "我媽"),
    "father": ("爸爸", "父亲", "父親", "我爸"),
    "wife": ("妻子", "老婆", "太太"),
    "husband": ("丈夫", "老公", "先生"),
    "child": ("孩子", "小孩"),
    "son": ("儿子", "兒子"),
    "daughter": ("女儿", "女兒"),
    "spouse": ("配偶", "爱人", "愛人"),
    "grandmother": ("奶奶", "外婆", "姥姥", "祖母", "外祖母"),
    "grandfather": ("爷爷", "爺爺", "外公", "姥爷", "祖父", "外祖父"),
}
_ID_ROLES = {
    "self": "self", "me": "self", "myself": "self", "user": "self",
    "mom": "mother", "mother": "mother", "mum": "mother",
    "dad": "father", "father": "father",
    "wife": "wife", "husband": "husband", "spouse": "spouse",
    "child": "child", "son": "son", "daughter": "daughter",
    "grandmother": "grandmother", "grandma": "grandmother",
    "grandfather": "grandfather", "grandpa": "grandfather",
}
_POSSESSIVE_SELF = re.compile(
    r"^(?:的)?(?:妈妈|媽媽|妈|媽|母亲|母親|爸爸|爸|父亲|父親|妻子|老婆|丈夫|老公|"
    r"孩子|儿子|兒子|女儿|女兒|家人|配偶|爱人|愛人|先生|太太|们|們|"
    r"奶奶|外婆|姥姥|祖母|外祖母|爷爷|爺爺|外公|姥爷|祖父|外祖父)"
)


def _snapshot(ledger: FactLedger | dict | None) -> FactLedger:
    if ledger is None:
        return FactLedger()
    if isinstance(ledger, FactLedger):
        ledger = ledger.model_dump()
    return FactLedger.model_validate(ledger)


def _canonical(number: Decimal) -> str:
    if not number.is_finite() or number < 0:
        raise ValueError("numeric facts must be finite and nonnegative")
    result = format(number, "f")
    if "." in result:
        result = result.rstrip("0").rstrip(".")
    return "0" if number == 0 else result


def _decimal(number: str, unit: str) -> Decimal:
    try:
        with localcontext() as context:
            context.prec = 2048
            value = Decimal(number.replace(",", ""))
            if unit:
                value *= Decimal(1000 if unit == "千" else 10000)
            _canonical(value)
            return value
    except InvalidOperation as error:
        raise ValueError("invalid numeric fact") from error


def _numeric_value(field: FactField, value: str) -> Decimal:
    suffix = r"(?:岁|歲)?" if field == "age" else r"(?:元|块|塊)?(?:\s*(?:/年|每年))?"
    prefix = "" if field == "age" else r"(?:人民币|人民幣|[¥￥])?\s*"
    match = re.fullmatch(rf"{prefix}({_NUMBER})\s*([千万]?)\s*{suffix}", value.strip())
    if not match:
        raise ValueError("age and annual_budget require a plain finite numeric value")
    number = _decimal(match.group(1), match.group(2))
    if field == "age" and number > 130:
        raise ValueError("age must be between 0 and 130 years")
    return number


def _ground_numeric(
    field: FactField, value: str, quote: str, within: tuple[int, int] | None = None,
) -> str:
    number = _numeric_value(field, value)
    matches = list(_QUOTE_NUMBER.finditer(quote))
    # A follow-up turn often carries several numbers (age + budget). Only the
    # numbers inside the quoted span decide whether this value is unambiguous;
    # context before/after the span is still checked below for month/year cues.
    scoped = matches if within is None else [
        match for match in matches
        if match.start() >= within[0]
        and (match.end("unit") if match.group("unit") else match.end("number")) <= within[1]
    ]
    for index, match in enumerate(matches):
        numeric_end = match.end("unit") if match.group("unit") else match.end("number")
        if within is not None and (match.start() < within[0] or numeric_end > within[1]):
            continue
        try:
            candidate = _decimal(match.group("number"), match.group("unit"))
        except ValueError:
            continue
        if candidate != number:
            continue
        before = quote[matches[index - 1].end() if index else 0:match.start()]
        after = quote[match.end():]
        if field == "annual_budget":
            periods = list(_BUDGET_PERIOD.finditer(before))
            if ((periods and periods[-1].lastgroup == "month") or _MONTHLY_SUFFIX.match(after)):
                continue
        elif re.match(r"\s*(?:个|個)?月|\s*months?\b", after, re.IGNORECASE):
            continue
        age_context = bool(_AGE_WORDS.search(before) or re.match(r"\s*[岁歲]", after))
        budget_context = bool(_BUDGET_WORDS.search(before) or re.match(r"\s*(?:元|块|塊|人民币|人民幣)", after))
        relevant, opposite = (age_context, budget_context) if field == "age" else (budget_context, age_context)
        if not opposite and (relevant or len(scoped) == 1):
            return _canonical(number)
    raise ValueError(f"{field} value is not grounded in its quoted numeric claim")


def _ground_value(fact: FactUpdate) -> str:
    if fact.field in ("age", "annual_budget"):
        return _ground_numeric(fact.field, fact.value, fact.source_quote)
    if fact.field == "health_notes" and fact.value != fact.source_quote.strip():
        raise ValueError("health_notes must preserve the complete exact health assertion")
    if fact.value in fact.source_quote:
        return fact.value
    raise ValueError("text fact must be quoted literally")


def _alias_present(alias: str, text: str) -> bool:
    start = 0
    while (position := text.find(alias, start)) >= 0:
        tail = text[position + len(alias):]
        if alias != "我" or not _POSSESSIVE_SELF.match(tail):
            if not (alias[-1].isascii() and alias[-1].isalnum() and tail and tail[0].isascii() and tail[0].isalnum()):
                return True
        start = position + 1
    return False


def _label_role(label: str) -> str | None:
    roles = {role for role, aliases in _ROLE_ALIASES.items()
             if any(_alias_present(alias, label) for alias in aliases)}
    return next(iter(roles)) if len(roles) == 1 else None


def _id_role(subject_id: str) -> str | None:
    roles = {_ID_ROLES[token] for token in re.split(r"[-_]", subject_id.lower()) if token in _ID_ROLES}
    return next(iter(roles)) if len(roles) == 1 else None


def _quoted_roles(text: str) -> set[str]:
    return {name for name, aliases in _ROLE_ALIASES.items()
            if any(_alias_present(alias, text) for alias in aliases)}


def _identity_keys(fact: FactUpdate) -> set[str]:
    keys = {"label:" + fact.subject_label.casefold()}
    roles = {_id_role(fact.subject_id), _label_role(fact.subject_label)} - {None}
    if fact.field == "insured_person":
        roles.update({_label_role(fact.value)} - {None})
    keys.update("role:" + role for role in roles)
    return keys


def _validate_identity_map(records: list[FactRecord], proposed: FactUpdate | None = None) -> None:
    owners: dict[str, str] = {}
    for fact in [*records, *([proposed] if proposed is not None else [])]:
        for key in _identity_keys(fact):
            owner = owners.setdefault(key, fact.subject_id)
            if owner != fact.subject_id:
                raise ValueError("an existing subject label or role must keep its original subject_id; clarify identity instead of assigning a new id")


def _ground_subject(
    fact: FactUpdate, records: list[FactRecord], *,
    active_subject_id: str | None = None, current_message: str = "",
) -> None:
    _validate_identity_map(records, fact)
    prior = [record for record in records if record.subject_id == fact.subject_id]
    roles = {role for role in [_id_role(fact.subject_id), _label_role(fact.subject_label),
                              *(_label_role(record.subject_label) for record in prior)] if role}
    if len(roles) > 1:
        raise ValueError("subject id and label must refer to the same person")
    role = next(iter(roles)) if roles else None
    quoted_roles = _quoted_roles(fact.source_quote)
    if quoted_roles and (role is None or quoted_roles != {role}):
        raise ValueError("quote must identify only the intended subject; use a narrower quote")
    explicit = _alias_present(fact.subject_label, fact.source_quote)
    if role and _label_role(fact.subject_label) == role:
        explicit = explicit or role in quoted_roles
    if explicit:
        return
    subjects = {record.subject_id for record in records}
    same_label = any(record.subject_label == fact.subject_label or
                     (role is not None and _label_role(record.subject_label) == role)
                     or (record.field == "insured_person" and record.value == fact.subject_label)
                     for record in prior)
    if subjects == {fact.subject_id} and same_label and not quoted_roles:
        return
    # A subjectless follow-up ("79，3000内，...") may inherit the explicitly
    # selected insured subject. Neither the quote nor its whole turn may name a
    # different person; "我" is the purchaser and does not create ambiguity.
    other_roles = _quoted_roles(current_message) - {"self"}
    if (active_subject_id == fact.subject_id and same_label and not quoted_roles
            and not other_roles):
        return
    raise ValueError("unlabelled fact needs one established subject or explicit subject clarification")


def _validate_source_context(fact: FactUpdate, message: str) -> None:
    """A shortened quote must not hide contradictory context in its source."""
    if not _alias_present(fact.subject_label, fact.source_quote) and not _quoted_roles(fact.source_quote):
        source_roles = _quoted_roles(message)
        role = _id_role(fact.subject_id) or _label_role(fact.subject_label)
        if source_roles and source_roles != {role}:
            raise ValueError("short quote omits an ambiguous or different subject in the real statement")
    if fact.field not in ("age", "annual_budget", "health_notes"):
        return
    start = 0
    while (position := message.find(fact.source_quote, start)) >= 0:
        end = position + len(fact.source_quote)
        if fact.field in ("age", "annual_budget"):
            _ground_numeric(fact.field, fact.value, message, within=(position, end))
        else:
            # Preserve the actual assertion rather than trying to enumerate
            # every negation, diagnosis qualifier, language or conditional.
            boundaries_before = list(_ASSERTION_BOUNDARY.finditer(message, 0, position))
            clause_start = boundaries_before[-1].end() if boundaries_before else 0
            boundary_after = _ASSERTION_BOUNDARY.search(message, end)
            clause_end = boundary_after.start() if boundary_after else len(message)
            if message[clause_start:position].strip() or message[end:clause_end].strip():
                raise ValueError("health quote must preserve a complete original assertion, not a shortened disease or qualifier")
        start = position + 1


def _update_data(fact: FactUpdate) -> dict:
    return {name: getattr(fact, name) for name in FactUpdate.model_fields}


def _fingerprint(fact: FactUpdate) -> str:
    return json.dumps(_update_data(fact), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _set_statuses(records: list[FactRecord]) -> None:
    superseded = {record.supersedes for record in records if record.supersedes}
    groups: dict[tuple[str, str], list[FactRecord]] = defaultdict(list)
    for record in records:
        if record.fact_id in superseded:
            record.status = "superseded"
        else:
            groups[(record.subject_id, record.field)].append(record)
    for group in groups.values():
        conflict = len({record.value for record in group}) > 1
        for record in group:
            record.status = "conflict" if conflict else ("confirmed" if record.confirmed else "uncertain")


def _validate_history(records: list[FactRecord], user_messages: list[str]) -> None:
    _validate_identity_map(records)
    by_id = {record.fact_id: record for record in records}
    if len(by_id) != len(records):
        raise ValueError("fact identities must be unique")
    targets: set[str] = set()
    for record in records:
        if record.source_turn >= len(user_messages) or record.source_quote not in user_messages[record.source_turn]:
            raise ValueError("stored fact source does not match a real user turn")
        _validate_source_context(record, user_messages[record.source_turn])
        if _ground_value(record) != record.value:
            raise ValueError("stored numeric facts must be normalized")
        if record.supersedes:
            target = by_id.get(record.supersedes)
            if (target is None or record.supersedes in targets or
                    (target.subject_id, target.field) != (record.subject_id, record.field) or
                    record.source_turn <= target.source_turn):
                raise ValueError("stored correction must reference one earlier fact for the same subject and field")
            targets.add(record.supersedes)
    supplied = [record.status for record in records]
    _set_statuses(records)
    if supplied != [record.status for record in records]:
        raise ValueError("stored fact statuses do not match their correction history")


def apply_fact_updates(
    previous: FactLedger | dict | None,
    updates: list[FactUpdate],
    user_messages: list[str],
    *,
    active_subject_id: str | None = None,
) -> FactLedger:
    """Apply an atomic batch without mutating prior state.

    Different active values remain conflicts until a later user statement
    explicitly supersedes a specific active record. Replayed facts, including
    superseded originals and corrections, are no-ops. Ambiguous repeated
    correction quotes require a more specific quote.
    """
    if not isinstance(user_messages, list) or any(not isinstance(message, str) for message in user_messages):
        raise ValueError("user_messages must contain only real user-message strings")
    if not isinstance(updates, list) or len(updates) > 24:
        raise ValueError("at most 24 fact updates are allowed per batch")
    ledger = _snapshot(previous)
    records = ledger.records
    _validate_history(records, user_messages)
    baseline_latest: dict[tuple[str, str], int] = {}
    for record in records:
        if record.status != "superseded":
            key = (record.subject_id, record.field)
            baseline_latest[key] = max(baseline_latest.get(key, -1), record.source_turn)
    seen = {_fingerprint(record) for record in records}
    for proposed in updates:
        fact = FactUpdate.model_validate(proposed.model_dump() if isinstance(proposed, FactUpdate) else proposed)
        fact.value = _ground_value(fact)
        fingerprint = _fingerprint(fact)
        if fingerprint in seen:
            continue
        turns = [index for index, message in enumerate(user_messages) if fact.source_quote in message]
        if not turns:
            raise ValueError("source quote must be an exact substring of a real user statement")
        if len(turns) > 1:
            raise ValueError("source quote occurs in multiple user turns; quote a more specific statement")
        source_turn = turns[0]
        _ground_subject(fact, records, active_subject_id=active_subject_id,
                        current_message=user_messages[source_turn])
        _validate_source_context(fact, user_messages[source_turn])
        if fact.supersedes:
            target = next((record for record in records if record.fact_id == fact.supersedes), None)
            key = (fact.subject_id, fact.field)
            if (target is None or target.status == "superseded" or
                    (target.subject_id, target.field) != key):
                raise ValueError("supersedes must identify an active fact for the same subject and field")
            if source_turn <= max(target.source_turn, baseline_latest.get(key, -1)):
                raise ValueError("a correction requires an unambiguously newer real user turn")
        if len(records) >= 200:
            raise ValueError("fact ledger cannot exceed 200 historical records")
        identity = hashlib.sha256(f"{source_turn}:{fingerprint}".encode("utf-8")).hexdigest()[:32]
        records.append(FactRecord(
            **_update_data(fact), fact_id=f"fact_{identity}", source_turn=source_turn,
            status="confirmed" if fact.confirmed else "uncertain",
        ))
        seen.add(fingerprint)
        _set_statuses(records)
    return ledger


def active_fact_conflicts(ledger: FactLedger | dict | None, subject_id: str | None = None) -> list[FactRecord]:
    """Return independent records involved in unresolved active conflicts."""
    snapshot = _snapshot(ledger)
    _set_statuses(snapshot.records)
    return [record for record in snapshot.records if record.status == "conflict"
            and (subject_id is None or record.subject_id == subject_id)]


def confirmed_budget(ledger: FactLedger | dict | None, subject_id: str) -> Decimal | None:
    """Return only this subject's confirmed annual budget, never a guess."""
    snapshot = _snapshot(ledger)
    _set_statuses(snapshot.records)
    budgets = [record for record in snapshot.records if record.subject_id == subject_id
               and record.field == "annual_budget" and record.status != "superseded"]
    if any(record.status == "conflict" for record in budgets):
        raise FactConflictError("annual budget has unresolved conflicting user facts")
    confirmed = [record for record in budgets if record.confirmed and record.status == "confirmed"]
    if not confirmed:
        return None
    return _numeric_value("annual_budget", confirmed[0].value)


def _has_explicit_numeric_budget(message: str) -> bool:
    """Recognize a clear budget cue and numeric token, not a new fact/value."""
    for clause in _ASSERTION_BOUNDARY.split(message):
        if not _EXPLICIT_BUDGET_CUE.search(clause):
            continue
        for number in _QUOTE_NUMBER.finditer(clause):
            before, after = clause[:number.start()], clause[number.end():]
            if re.match(r"\s*(?:岁|歲|(?:个|個)?月|years?\s+old)", after, re.IGNORECASE):
                continue
            if (_EXPLICIT_BUDGET_CUE.search(before)
                    or re.match(r"\s*(?:元|块|塊)?\s*(?:的)?(?:预算|預算|budget\b)", after, re.IGNORECASE)):
                return True
    return False


def _clearly_other_budget_subject(message: str, subject_id: str, records: list[FactRecord]) -> bool:
    roles = _quoted_roles(message)
    mentioned = {record.subject_id for record in records
                 if _alias_present(record.subject_label, message)}
    if len(roles) > 1 or len(mentioned) > 1 or subject_id in mentioned:
        return False
    own_records = [record for record in records if record.subject_id == subject_id]
    own_roles = {_id_role(subject_id), *(_label_role(record.subject_label) for record in own_records)} - {None}
    if len(roles) == 1 and len(own_roles) == 1 and roles.isdisjoint(own_roles):
        return True
    # Only one explicitly known other subject is safe to skip. Missing or
    # multiple labels remain pending; do not guess which family member it is.
    return len(mentioned) == 1 and subject_id not in mentioned and len(roles) <= 1


def pending_budget_turns(
    ledger: FactLedger | dict | None, user_messages: list[str], subject_id: str,
) -> list[int]:
    """Find newer explicit numeric budget statements not yet represented.

    This freshness guard never extracts an amount, creates a record or resolves
    semantics. It recognizes literal 预算/預算/budget cues with Arabic numbers;
    clearly other-person statements are skipped, while ambiguous/multi-person
    ones require processing. A later sourced budget reconfirmation can cover
    older mentions. Broader paraphrases remain the agents' responsibility.
    """
    if not isinstance(user_messages, list) or any(not isinstance(message, str) for message in user_messages):
        raise ValueError("user_messages must contain only real user-message strings")
    snapshot = _snapshot(ledger)
    _validate_history(snapshot.records, user_messages)
    latest = max((record.source_turn for record in snapshot.records
                  if record.subject_id == subject_id and record.field == "annual_budget"
                  and record.status in ("confirmed", "uncertain")), default=-1)
    return [turn for turn in range(latest + 1, len(user_messages))
            if _has_explicit_numeric_budget(user_messages[turn])
            and not _clearly_other_budget_subject(user_messages[turn], subject_id, snapshot.records)]
