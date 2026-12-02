"""Serve locally archived original PDF bytes by their verified SHA-256."""

from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path
from fastapi.responses import Response

from app.rag.pdf_provenance import archived_pdf_path


router = APIRouter(prefix="/api/v1/clauses", tags=["clauses"])


@router.get("/{source_sha256}/pdf", response_class=Response)
def original_clause_pdf(
    source_sha256: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
) -> Response:
    try:
        path = archived_pdf_path(source_sha256)
        content = path.read_bytes()
        # Return the verified in-memory bytes rather than asking FileResponse
        # to reopen a mutable path after the integrity check has completed.
        if sha256(content).hexdigest() != source_sha256:
            raise ValueError("Archived PDF changed while being read")
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail="Original clause PDF is unavailable") from error
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=409, detail="Original clause PDF failed its integrity check") from error
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{source_sha256}.pdf"',
            "X-Content-Type-Options": "nosniff",
        },
    )
