from ..models.role import Role
from .user_authorization import ADMINISTRATOR_ROLE, OPERATOR_ROLE


def is_exact_role_name(role_name):
    """Return True only for the stored spelling of a role name.

    Database collation can make a lookup by name case-insensitive or
    accent-insensitive. Authorization decisions are made in Python, so the
    submitted spelling must exactly match the role that would be stored.
    """
    return role_name in [role.name for role in Role.query.all()]


def apikey_administration_error(actor, apikey=None,
                                requested_role_name=None,
                                create=False):
    """Return an API-key authorization error for a non-Administrator, or ``None``."""
    if actor.role.name == ADMINISTRATOR_ROLE:
        return None

    if requested_role_name == ADMINISTRATOR_ROLE:
        if actor.role.name == OPERATOR_ROLE:
            if create:
                return 'Operator cannot create an Administrator API key'
            return 'Operator cannot grant the Administrator API key role'
        return 'You do not have permission to grant the Administrator API key role'

    if (apikey is not None and apikey.role is not None
            and apikey.role.name == ADMINISTRATOR_ROLE):
        if actor.role.name == OPERATOR_ROLE:
            return 'Operator cannot modify an Administrator API key'
        return 'Only an Administrator may modify an Administrator API key'

    return None
