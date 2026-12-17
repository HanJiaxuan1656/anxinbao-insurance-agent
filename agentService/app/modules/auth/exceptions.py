from app.core.exceptions import ApplicationError


class AuthenticationError(ApplicationError):
    """未登录、凭据无效或登录已过期。"""

    status_code = 401
    code = "UNAUTHORIZED"
    message = "请先登录或登录已过期"


class InvalidCredentialsError(ApplicationError):
    """用户名、邮箱或密码错误。"""

    status_code = 401
    code = "INVALID_CREDENTIALS"
    message = "用户名/邮箱或密码错误"


class AmbiguousLoginAccountError(ApplicationError):
    """历史登录标识匹配多个账户，需要显式选择登录方式。"""

    status_code = 409
    code = "AMBIGUOUS_LOGIN_ACCOUNT"
    message = "此账号同时匹配多个用户，请选择“用户名”或“邮箱”登录"


class InactiveUserError(ApplicationError):
    """账户已停用或不可用。"""

    status_code = 403
    code = "USER_INACTIVE"
    message = "当前账号已被停用，请联系客服"


class UserAlreadyExistsError(ApplicationError):
    """用户名或邮箱已被注册。"""

    status_code = 409
    code = "USER_ALREADY_EXISTS"
    message = "用户名或邮箱已被注册"
