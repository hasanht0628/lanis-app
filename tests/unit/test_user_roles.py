import pytest

from app.core.errors import PermanentBusinessError, PermissionDeniedError
from app.db.models import UserRole
from app.services.user_roles import authorize_role_assignment, validate_roles


def test_valid_roles_are_normalised() -> None:
    assert validate_roles(["attorney", "reviewer"]) == [UserRole.ATTORNEY, UserRole.REVIEWER]


@pytest.mark.parametrize(
    ("roles", "message"),
    [
        (["admin"], "Unknown role"),
        ([""], "Unknown role"),
        (["attorney", "attorney"], "Duplicate role"),
        ([], "at least one role"),
    ],
)
def test_invalid_roles_are_rejected(roles: list[str], message: str) -> None:
    with pytest.raises(PermanentBusinessError, match=message):
        validate_roles(roles)


def test_disabled_user_may_have_no_roles() -> None:
    assert validate_roles([], active=False) == []


def test_only_an_active_firm_admin_can_assign_roles() -> None:
    assigned = authorize_role_assignment(
        actor_roles=["firm_admin"], actor_active=True, new_roles=["attorney"]
    )
    assert assigned == [UserRole.ATTORNEY]

    for actor_roles, active in ((["attorney", "reviewer"], True), (["firm_admin"], False)):
        with pytest.raises(PermissionDeniedError):
            authorize_role_assignment(
                actor_roles=actor_roles, actor_active=active, new_roles=["operator"]
            )
