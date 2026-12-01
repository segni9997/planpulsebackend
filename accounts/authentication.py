"""Authentication classes for PlanPulse short-lived access tokens and sessions."""

from rest_framework import authentication, exceptions

from .models import UserSession


class BearerSessionAuthentication(authentication.BaseAuthentication):
    """Authenticates against UserSession access tokens (short-lived 15 min),
    with automatic workday absolute timeout check, and backward compatibility
    with DRF authtoken Token.
    Accepts:
        Authorization: Bearer <token>
        Authorization: Token <token>
    """

    keyword_bearer = "bearer"

    def authenticate(self, request):
        auth_header = authentication.get_authorization_header(request).split()
        if not auth_header:
            return None

        prefix = auth_header[0].decode("utf-8").lower()
        if prefix != self.keyword_bearer:
            return None

        if len(auth_header) == 1:
            raise exceptions.AuthenticationFailed("Invalid token header. No credentials provided.")
        elif len(auth_header) > 2:
            raise exceptions.AuthenticationFailed("Invalid token header. Token string should not contain spaces.")

        token = auth_header[1].decode("utf-8")
        return self.authenticate_credentials(token, request)

    def authenticate_credentials(self, key: str, request=None):
        # 1. First check UserSession
        session = (
            UserSession.objects.filter(access_token=key, is_revoked=False)
            .select_related("user")
            .first()
        )
        if session is not None:
            if not session.user.is_active:
                raise exceptions.AuthenticationFailed("User account is inactive or disabled.")

            # Workday absolute timeout check
            if session.is_workday_expired:
                session.is_revoked = True
                session.save(update_fields=["is_revoked"])
                raise exceptions.AuthenticationFailed(
                    "Workday session has expired (absolute limit reached). Please sign in again.",
                    code="WORKDAY_TIMEOUT_EXPIRED",
                )

            if session.is_idle_expired:
                session.is_revoked = True
                session.save(update_fields=["is_revoked"])
                raise exceptions.AuthenticationFailed(
                    "Your session expired after inactivity. Please sign in again.",
                    code="IDLE_TIMEOUT_EXPIRED",
                )

            # Access token 15-minute expiry check
            if session.is_access_token_expired:
                raise exceptions.AuthenticationFailed(
                    "Access token has expired. Please refresh your session.",
                    code="TOKEN_EXPIRED",
                )

            return (session.user, session)

        raise exceptions.AuthenticationFailed("Invalid or expired authentication credentials.")

    def authenticate_header(self, request):
        return 'Bearer realm="api"'
