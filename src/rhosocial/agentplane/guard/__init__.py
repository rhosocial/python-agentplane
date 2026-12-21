# src/rhosocial/agentplane/guard/__init__.py

"""Architecture guard primitives shipped with the framework.

An application opts in by importing these checks in its own
``tests/conftest.py`` or a guard test::

    from rhosocial.agentplane.guard import (
        assert_no_action_methods,
        assert_no_bridges,
        assert_track_isolation,
    )

    def test_architecture():
        assert_no_action_methods(Path("src/myapp"))
        assert_track_isolation(Path("src/rhosocial/agentplane"))

The checks are static (AST/inspect), so they fail at test time, not runtime.
"""

from .rules import (
    assert_action_signature,
    assert_action_specs,
    assert_core_is_protocol_free,
    assert_domain_packages_do_not_import_providers,
    assert_environment_is_quarantined,
    assert_identity_not_action_input,
    assert_no_action_methods,
    assert_no_bridges,
    assert_no_mutable_instance_state,
    assert_surface_mandatory,
    assert_track_isolation,
    assert_typed_action_io,
    assert_validation_lives_in_models,
)

__all__ = [
    "assert_action_signature",
    "assert_action_specs",
    "assert_core_is_protocol_free",
    "assert_domain_packages_do_not_import_providers",
    "assert_environment_is_quarantined",
    "assert_identity_not_action_input",
    "assert_no_action_methods",
    "assert_no_bridges",
    "assert_no_mutable_instance_state",
    "assert_surface_mandatory",
    "assert_track_isolation",
    "assert_typed_action_io",
    "assert_validation_lives_in_models",
]
