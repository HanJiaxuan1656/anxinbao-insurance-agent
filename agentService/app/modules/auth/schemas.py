import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LoginType = Literal["auto", "username", "email"]


class RegisterRequest(BaseModel):
    """用户注册请求。"""

    username: str = Field(min_length=1, max_length=80, description="登录用户名")
    email: str = Field(min_length=3, max_length=160, description="绑定邮箱")
    password: str = Field(min_length=6, max_length=128, description="登录密码")
    display_name: str | None = Field(default=None, max_length=100, description="展示名称")

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        if not _EMAIL_PATTERN.fullmatch(value):
            raise ValueError("请输入有效的邮箱地址")
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("密码不能为空白字符")
        return value

    @field_validator("display_name", mode="before")
    @classmethod
    def normalize_display_name(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        return stripped or None


class LoginRequest(BaseModel):
    """用户登录请求（支持用户名或邮箱）。"""

    account: str = Field(min_length=1, max_length=160, description="用户名或邮箱")
    password: str = Field(min_length=1, max_length=128, description="登录密码")
    login_type: LoginType = Field(default="auto", description="自动识别、用户名或邮箱登录")

    @model_validator(mode="before")
    @classmethod
    def accept_username_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "account" not in data and "username" in data:
            return {**data, "account": data["username"]}
        return data

    @field_validator("account", mode="before")
    @classmethod
    def normalize_account(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class UserRead(BaseModel):
    """对外返回的用户信息，不包含密码字段。"""

    id: int
    username: str
    email: str
    display_name: str | None
    role: str = "user"
    status: str

    model_config = ConfigDict(from_attributes=True)


class AuthTokenResponse(BaseModel):
    """登录与注册成功返回的访问令牌与用户信息。"""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserRead
