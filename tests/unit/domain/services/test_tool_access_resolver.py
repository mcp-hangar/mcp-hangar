"""Unit tests for ToolAccessResolver domain service."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from mcp_hangar.domain.model.tool_catalog import ToolSchema
from mcp_hangar.domain.services import _policy_merge
from mcp_hangar.domain.services.tool_access_resolver import (
    ToolAccessResolver,
    get_tool_access_resolver,
    reset_tool_access_resolver,
)
from mcp_hangar.domain.value_objects import ToolAccessPolicy
from mcp_hangar.domain.value_objects.access import POLICY_KINDS, Caller, Target
from tests._access_decisions import may


@pytest.fixture
def resolver():
    """Create a fresh resolver for each test."""
    r = ToolAccessResolver()
    yield r
    r.clear_all()


@pytest.fixture(autouse=True)
def reset_global_resolver():
    """Reset global resolver before and after each test."""
    reset_tool_access_resolver()
    yield
    reset_tool_access_resolver()


class TestToolAccessResolverBasic:
    """Basic functionality tests."""

    def test_no_policy_returns_unrestricted(self, resolver):
        """Provider without policy should return unrestricted policy."""
        policy = _policy_merge.resolve_effective_policy(resolver, "test-provider")
        assert policy.is_unrestricted()

    def test_set_mcp_server_policy(self, resolver):
        """Setting provider policy should be retrievable."""
        policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_mcp_server_policy("grafana", policy)

        effective = _policy_merge.resolve_effective_policy(resolver, "grafana")
        assert not effective.is_unrestricted()
        assert not effective.is_tool_allowed("delete_dashboard")
        assert effective.is_tool_allowed("get_dashboard")

    def test_remove_provider_policy(self, resolver):
        """Removing provider policy should return to unrestricted."""
        policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_mcp_server_policy("grafana", policy)
        resolver.remove_provider_policy("grafana")

        effective = _policy_merge.resolve_effective_policy(resolver, "grafana")
        assert effective.is_unrestricted()

    def test_set_unrestricted_policy_removes_it(self, resolver):
        """Setting unrestricted policy should effectively remove it."""
        policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_mcp_server_policy("grafana", policy)

        # Set unrestricted
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy())

        effective = _policy_merge.resolve_effective_policy(resolver, "grafana")
        assert effective.is_unrestricted()


class TestToolAccessResolverGroupMerge:
    """Tests for group-level policy merging."""

    @pytest.mark.parametrize("kind", POLICY_KINDS)
    @pytest.mark.parametrize("warm_member_cache", [False, True])
    def test_group_without_member_does_not_use_tenant_as_member(self, resolver, kind, warm_member_cache):
        resolver.set_group_policy("group", ToolAccessPolicy(deny_list=("group_denied",)), kind=kind)
        resolver.set_standalone_member_policy(
            "group", "tenant", ToolAccessPolicy(deny_list=("tenant_denied",)), kind=kind
        )
        resolver.set_member_policy("group", "tenant", ToolAccessPolicy(deny_list=("member_denied",)), kind=kind)
        caller = Caller(tenant_id="tenant")
        if warm_member_cache:
            assert not may(resolver, Target.group("group", member_server="tenant", kind=kind), "member_denied", caller)

        target = Target.group("group", kind=kind)
        assert may(resolver, target, "member_denied", caller)
        assert not may(resolver, target, "group_denied", caller)
        assert not may(resolver, target, "tenant_denied", caller)

    def test_group_policy_applied_to_member(self, resolver):
        """Group policy should be applied to members."""
        group_policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_group_policy("monitoring", group_policy)
        resolver.set_member_policy("monitoring", "grafana-prod", ToolAccessPolicy(), mcp_server_id="grafana")

        effective = _policy_merge.resolve_effective_policy(
            resolver, "grafana", group_id="monitoring", member_server_id="grafana-prod"
        )
        assert not effective.is_tool_allowed("delete_dashboard")
        assert effective.is_tool_allowed("get_dashboard")

    def test_member_policy_adds_restrictions(self, resolver):
        """Member policy should add restrictions on top of group policy."""
        group_policy = ToolAccessPolicy(deny_list=("delete_*",))
        member_policy = ToolAccessPolicy(deny_list=("create_alert_rule",))

        resolver.set_group_policy("monitoring", group_policy)
        resolver.set_member_policy("monitoring", "grafana-prod", member_policy, mcp_server_id="grafana")

        effective = _policy_merge.resolve_effective_policy(
            resolver, "grafana", group_id="monitoring", member_server_id="grafana-prod"
        )
        # Both group and member denials should apply
        assert not effective.is_tool_allowed("delete_dashboard")
        assert not effective.is_tool_allowed("create_alert_rule")
        assert effective.is_tool_allowed("get_dashboard")

    def test_member_inherits_group_when_no_member_policy(self, resolver):
        """Member without own policy should inherit group policy only."""
        group_policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_group_policy("monitoring", group_policy)
        # No explicit member policy set
        resolver.set_member_policy("monitoring", "grafana-staging", ToolAccessPolicy(), mcp_server_id="grafana")

        effective = _policy_merge.resolve_effective_policy(
            resolver, "grafana", group_id="monitoring", member_server_id="grafana-staging"
        )
        assert not effective.is_tool_allowed("delete_dashboard")
        assert effective.is_tool_allowed("get_dashboard")


class TestToolAccessResolverThreeLevelMerge:
    """Tests for three-level policy merge: provider -> group -> member."""

    def test_provider_group_member_merge(self, resolver):
        """All three levels should merge correctly."""
        provider_policy = ToolAccessPolicy(allow_list=("get_*", "list_*", "create_*", "update_*"))
        group_policy = ToolAccessPolicy(deny_list=("create_alert_*", "update_alert_*"))
        member_policy = ToolAccessPolicy(deny_list=("update_dashboard",))

        resolver.set_mcp_server_policy("grafana", provider_policy)
        resolver.set_group_policy("monitoring", group_policy)
        resolver.set_member_policy("monitoring", "grafana-prod", member_policy, mcp_server_id="grafana")

        effective = _policy_merge.resolve_effective_policy(
            resolver, "grafana", group_id="monitoring", member_server_id="grafana-prod"
        )

        # Provider allows get_*, list_*, create_*, update_*
        # Group denies create_alert_*, update_alert_*
        # Member denies update_dashboard
        assert effective.is_tool_allowed("get_dashboard")
        assert effective.is_tool_allowed("list_datasources")
        assert effective.is_tool_allowed("create_dashboard")  # Not create_alert_*
        assert not effective.is_tool_allowed("create_alert_rule")  # Group deny
        assert not effective.is_tool_allowed("update_alert_rule")  # Group deny
        assert not effective.is_tool_allowed("update_dashboard")  # Member deny
        assert not effective.is_tool_allowed("delete_dashboard")  # Provider doesn't allow

    def test_standalone_provider_ignores_group_context(self, resolver):
        """Standalone provider should only use provider policy."""
        provider_policy = ToolAccessPolicy(deny_list=("delete_*",))
        group_policy = ToolAccessPolicy(deny_list=("create_*",))

        resolver.set_mcp_server_policy("math", provider_policy)
        resolver.set_group_policy("compute", group_policy)

        # Call without group context
        effective = _policy_merge.resolve_effective_policy(resolver, "math")
        assert not effective.is_tool_allowed("delete_value")
        assert effective.is_tool_allowed("create_value")  # Group policy not applied


class TestToolAccessResolverCache:
    """Tests for caching behavior."""

    @pytest.mark.parametrize("kind", POLICY_KINDS)
    @pytest.mark.parametrize("initial_mode", ["egress", "front_door"])
    def test_topology_change_invalidates_member_cache(self, resolver, kind, initial_mode):
        resolver.set_topology_mode(initial_mode)
        target = Target.group("group", member_server="server", kind=kind)
        assert may(resolver, target, "read") is (initial_mode == "egress")
        assert may(resolver, target, "read", Caller(tenant_id="tenant"))
        assert resolver._policy_cache

        resolver.set_topology_mode("front_door" if initial_mode == "egress" else "egress")

        assert not resolver._policy_cache
        assert may(resolver, target, "read") is (initial_mode != "egress")
        assert may(resolver, target, "read", Caller(tenant_id="tenant"))

    def test_group_without_member_uses_distinct_cache_key(self, resolver):
        """A group with no member must not share a cache entry with a same-named server."""
        resolver.set_topology_mode("egress")
        resolver.set_mcp_server_policy("pool", ToolAccessPolicy(allow_list=("ok",)))
        resolver.set_group_policy("pool", ToolAccessPolicy(deny_list=("ok",)))

        server_effective = _policy_merge.resolve_effective_policy(resolver, "pool")
        group_effective = _policy_merge.resolve_effective_policy(resolver, "pool", group_id="pool")
        assert server_effective.is_tool_allowed("ok")
        assert not group_effective.is_tool_allowed("ok")
        assert ("tool", "mcp_server:pool") in resolver._policy_cache
        assert ("tool", "group:pool") in resolver._policy_cache

    def test_cache_hit(self, resolver):
        """Second call should use cached policy."""
        policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_mcp_server_policy("grafana", policy)

        # First call computes and caches
        result1 = _policy_merge.resolve_effective_policy(resolver, "grafana")
        # Second call should hit cache
        result2 = _policy_merge.resolve_effective_policy(resolver, "grafana")

        assert result1 is result2  # Same object from cache

    def test_cache_invalidation_on_policy_change(self, resolver):
        """Changing policy should invalidate cache."""
        policy1 = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_mcp_server_policy("grafana", policy1)

        result1 = _policy_merge.resolve_effective_policy(resolver, "grafana")
        assert not result1.is_tool_allowed("delete_dashboard")

        # Change policy
        policy2 = ToolAccessPolicy(deny_list=("create_*",))
        resolver.set_mcp_server_policy("grafana", policy2)

        result2 = _policy_merge.resolve_effective_policy(resolver, "grafana")
        assert result2.is_tool_allowed("delete_dashboard")
        assert not result2.is_tool_allowed("create_dashboard")

    def test_cache_invalidation_explicit(self, resolver):
        """Explicit invalidation should clear cache and force recomputation."""
        policy = ToolAccessPolicy(deny_list=("delete_*",))
        resolver.set_mcp_server_policy("grafana", policy)

        # First resolve - populates cache
        result1 = _policy_merge.resolve_effective_policy(resolver, "grafana")

        # Verify cache is populated
        assert len(resolver._policy_cache) == 1

        # Invalidate cache
        resolver.invalidate_cache("grafana")

        # Verify cache is cleared
        assert len(resolver._policy_cache) == 0

        # Second resolve - should recompute
        result2 = _policy_merge.resolve_effective_policy(resolver, "grafana")

        # Verify cache is repopulated
        assert len(resolver._policy_cache) == 1

        # Both results should behave the same (same policy)
        assert result1.is_tool_allowed("get_dashboard") == result2.is_tool_allowed("get_dashboard")

    def test_cache_invalidation_all(self, resolver):
        """Invalidating all should clear entire cache."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(deny_list=("delete_*",)))
        resolver.set_mcp_server_policy("prometheus", ToolAccessPolicy(deny_list=("create_*",)))

        _policy_merge.resolve_effective_policy(resolver, "grafana")
        _policy_merge.resolve_effective_policy(resolver, "prometheus")

        resolver.invalidate_cache(None)  # Invalidate all

        # Both should be recomputed
        assert len(resolver._policy_cache) == 0


class TestToolAccessResolverFiltering:
    """Tests for tool filtering methods."""

    def test_is_tool_allowed(self, resolver):
        """is_tool_allowed should check against effective policy."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(deny_list=("delete_*",)))

        assert _policy_merge.is_allowed(resolver, "grafana", "get_dashboard")
        assert not _policy_merge.is_allowed(resolver, "grafana", "delete_dashboard")

    def test_filter_tools(self, resolver):
        """Only the tool schemas the effective policy allows should remain."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(deny_list=("delete_*", "create_alert_*")))

        tools = [
            ToolSchema(name="get_dashboard", description="Get dashboard", input_schema={}),
            ToolSchema(name="delete_dashboard", description="Delete dashboard", input_schema={}),
            ToolSchema(name="create_alert_rule", description="Create alert", input_schema={}),
            ToolSchema(name="list_datasources", description="List datasources", input_schema={}),
        ]

        filtered = [t for t in tools if _policy_merge.is_allowed(resolver, "grafana", t.name)]

        assert len(filtered) == 2
        assert filtered[0].name == "get_dashboard"
        assert filtered[1].name == "list_datasources"

    def test_filter_tool_dicts(self, resolver):
        """Only the tool dictionaries the effective policy allows should remain."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(allow_list=("get_*", "list_*")))

        tools = [
            {"name": "get_dashboard", "description": "Get dashboard"},
            {"name": "delete_dashboard", "description": "Delete dashboard"},
            {"name": "list_datasources", "description": "List datasources"},
        ]

        filtered = [t for t in tools if _policy_merge.is_allowed(resolver, "grafana", t["name"])]

        assert len(filtered) == 2
        assert filtered[0]["name"] == "get_dashboard"
        assert filtered[1]["name"] == "list_datasources"

    def test_filter_with_unrestricted_returns_all(self, resolver):
        """Filtering with unrestricted policy should return all tools."""
        tools = [
            ToolSchema(name="get_dashboard", description="", input_schema={}),
            ToolSchema(name="delete_dashboard", description="", input_schema={}),
        ]

        filtered = [t for t in tools if _policy_merge.is_allowed(resolver, "unrestricted-provider", t.name)]
        assert len(filtered) == 2


class TestToolAccessResolverThreadSafety:
    """Tests for thread safety."""

    def test_concurrent_resolve_calls(self, resolver):
        """Concurrent resolve calls should not corrupt state."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(deny_list=("delete_*",)))

        results = []

        def resolve():
            policy = _policy_merge.resolve_effective_policy(resolver, "grafana")
            results.append(policy.is_tool_allowed("get_dashboard"))
            results.append(not policy.is_tool_allowed("delete_dashboard"))

        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(resolve) for _ in range(100)]
            for f in futures:
                f.result()

        # All results should be True (correct behavior)
        assert all(results)

    def test_concurrent_policy_updates(self, resolver):
        """Concurrent policy updates should not corrupt state."""

        def update_and_check(i):
            policy = ToolAccessPolicy(deny_list=(f"tool_{i}",))
            resolver.set_mcp_server_policy("test", policy)
            effective = _policy_merge.resolve_effective_policy(resolver, "test")
            # Just verify it doesn't raise
            return effective is not None

        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(update_and_check, i) for i in range(50)]
            results = [f.result() for f in futures]

        assert all(results)


class TestToolAccessResolverGlobalSingleton:
    """Tests for global singleton access."""

    def test_get_returns_same_instance(self):
        """get_tool_access_resolver should return same instance."""
        resolver1 = get_tool_access_resolver()
        resolver2 = get_tool_access_resolver()
        assert resolver1 is resolver2

    def test_reset_creates_new_instance(self):
        """reset_tool_access_resolver should create new instance."""
        resolver1 = get_tool_access_resolver()
        resolver1.set_mcp_server_policy("test", ToolAccessPolicy(deny_list=("x",)))

        reset_tool_access_resolver()

        resolver2 = get_tool_access_resolver()
        # New instance should not have the policy
        assert _policy_merge.resolve_effective_policy(resolver2, "test").is_unrestricted()


class TestToolAccessResolverPolicySummary:
    """Tests for get_policy_summary method."""

    def test_summary_no_policy(self, resolver):
        """Summary for provider without policy."""
        summary = resolver.get_policy_summary("unknown")
        assert summary["active"] is False
        assert summary["unrestricted"] is True

    def test_summary_with_deny_list(self, resolver):
        """Summary for provider with deny_list."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(deny_list=("delete_*",)))
        summary = resolver.get_policy_summary("grafana")
        assert summary["active"] is True
        assert summary["unrestricted"] is False
        assert summary["has_allow_list"] is False
        assert summary["has_deny_list"] is True

    def test_summary_with_allow_list(self, resolver):
        """Summary for provider with allow_list."""
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(allow_list=("get_*",)))
        summary = resolver.get_policy_summary("grafana")
        assert summary["active"] is True
        assert summary["unrestricted"] is False
        assert summary["has_allow_list"] is True
        assert summary["has_deny_list"] is False


class TestToolAccessResolverGlobalPolicy:
    """Tests for _global policy fallback (agent-pushed global deny/allow)."""

    def test_global_deny_applies_to_provider_without_policy(self, resolver):
        resolver.set_mcp_server_policy("_global", ToolAccessPolicy(deny_list=("delete_*",)))

        assert not _policy_merge.is_allowed(resolver, "any-provider", "delete_something")
        assert _policy_merge.is_allowed(resolver, "any-provider", "get_something")

    def test_global_allow_list_applies_to_provider_without_policy(self, resolver):
        resolver.set_mcp_server_policy("_global", ToolAccessPolicy(allow_list=("get_*", "list_*")))

        assert _policy_merge.is_allowed(resolver, "any-provider", "get_data")
        assert not _policy_merge.is_allowed(resolver, "any-provider", "delete_data")

    def test_provider_policy_merges_with_global(self, resolver):
        resolver.set_mcp_server_policy("_global", ToolAccessPolicy(deny_list=("delete_*",)))
        resolver.set_mcp_server_policy("grafana", ToolAccessPolicy(deny_list=("create_alert_*",)))

        assert not _policy_merge.is_allowed(resolver, "grafana", "delete_dashboard")
        assert not _policy_merge.is_allowed(resolver, "grafana", "create_alert_rule")
        assert _policy_merge.is_allowed(resolver, "grafana", "get_dashboard")

    def test_global_deny_cannot_be_overridden_by_provider_allow(self, resolver):
        resolver.set_mcp_server_policy("_global", ToolAccessPolicy(deny_list=("rm_*",)))
        resolver.set_mcp_server_policy("dangerous", ToolAccessPolicy(allow_list=("rm_prod", "rm_staging")))

        assert not _policy_merge.is_allowed(resolver, "dangerous", "rm_prod")
        assert not _policy_merge.is_allowed(resolver, "dangerous", "rm_staging")

    def test_global_allow_list_intersects_with_provider_allow_list(self, resolver):
        resolver.set_mcp_server_policy("_global", ToolAccessPolicy(allow_list=("get_*", "add")))
        resolver.set_mcp_server_policy("math", ToolAccessPolicy(allow_list=("add", "multiply")))

        assert _policy_merge.is_allowed(resolver, "math", "add")
        assert not _policy_merge.is_allowed(resolver, "math", "multiply")
        assert not _policy_merge.is_allowed(resolver, "math", "get_data")

    def test_no_policy_without_global_is_still_unrestricted(self, resolver):
        policy = _policy_merge.resolve_effective_policy(resolver, "provider-with-no-policy")
        assert policy.is_unrestricted()

    def test_global_approval_list_applies_to_provider_without_policy(self, resolver):
        resolver.set_mcp_server_policy("_global", ToolAccessPolicy(approval_list=("power_*",)))
        policy = _policy_merge.resolve_effective_policy(resolver, "any-provider")

        assert policy.requires_approval("power_delete")
        assert not policy.requires_approval("get_data")


class TestUnloadingAServerRetiresEveryKind:
    """Unloading a mcp_server must not leave a predecessor's policy behind.

    `remove_mcp_server_policy` is the hot-unload path. Since #1028 a server can
    carry three policies -- tool, prompt and resource -- and an id that has been
    unloaded is free to be loaded again, so anything left behind would govern
    whatever server inherits the id next.
    """

    def test_every_kind_is_removed(self, resolver):
        for kind in ("tool", "prompt", "resource"):
            resolver.set_mcp_server_policy("srv", ToolAccessPolicy(deny_list=("secret_*",)), kind=kind)

        resolver.remove_mcp_server_policy("srv")

        for kind in ("tool", "prompt", "resource"):
            assert _policy_merge.resolve_effective_policy(resolver, "srv", kind=kind).is_unrestricted(), (
                f"{kind} policy survived the unload"
            )

    def test_a_reloaded_id_is_not_governed_by_its_predecessor(self, resolver):
        resolver.set_mcp_server_policy("srv", ToolAccessPolicy(deny_list=("*",)), kind="prompt")
        resolver.remove_mcp_server_policy("srv")

        # A new server takes the id and declares nothing about prompts.
        assert _policy_merge.is_allowed(resolver, "srv", "any_prompt", kind="prompt")

    def test_another_server_is_untouched(self, resolver):
        resolver.set_mcp_server_policy("other", ToolAccessPolicy(deny_list=("secret_*",)), kind="prompt")
        resolver.set_mcp_server_policy("srv", ToolAccessPolicy(deny_list=("secret_*",)), kind="prompt")

        resolver.remove_mcp_server_policy("srv")

        assert not _policy_merge.is_allowed(resolver, "other", "secret_x", kind="prompt")


class TestRemovingAGroupOrMemberRetiresEveryKind:
    """`remove_group_policy` / `remove_member_policy` mirror the server remover.

    Both used to pop the default kind only, so a prompt or resource policy
    outlived the removal for an id that is free to be used again (#1138).
    Nothing in production calls either yet; the first caller must not inherit
    the defect.
    """

    def test_group_remover_drops_every_kind(self, resolver):
        for kind in ("tool", "prompt", "resource"):
            resolver.set_group_policy("grp", ToolAccessPolicy(deny_list=("secret_*",)), kind=kind)

        resolver.remove_group_policy("grp")

        assert not [s for s, _ in resolver.iter_registered_policies(kind=None) if s.startswith("group:grp")]

    def test_member_remover_drops_every_kind(self, resolver):
        for kind in ("tool", "prompt", "resource"):
            resolver.set_member_policy("grp", "m1", ToolAccessPolicy(deny_list=("secret_*",)), "srv", kind=kind)
        # Warm the prompt cache entry so a stale hit would be visible.
        assert not _policy_merge.is_allowed(
            resolver, "srv", "secret_x", kind="prompt", group_id="grp", member_server_id="m1"
        )

        resolver.remove_member_policy("grp", "m1")

        assert not [s for s, _ in resolver.iter_registered_policies(kind=None) if s.startswith("group:grp")]
        assert _policy_merge.is_allowed(
            resolver, "srv", "secret_x", kind="prompt", group_id="grp", member_server_id="m1"
        )

    def test_another_group_and_member_are_untouched(self, resolver):
        resolver.set_group_policy("other", ToolAccessPolicy(deny_list=("secret_*",)), kind="prompt")
        resolver.set_member_policy("grp", "m2", ToolAccessPolicy(deny_list=("secret_*",)), "srv", kind="prompt")
        resolver.set_group_policy("grp", ToolAccessPolicy(deny_list=("secret_*",)), kind="prompt")
        resolver.set_member_policy("grp", "m1", ToolAccessPolicy(deny_list=("secret_*",)), "srv", kind="prompt")

        resolver.remove_group_policy("grp")
        resolver.remove_member_policy("grp", "m1")

        assert sorted(s for s, _ in resolver.iter_registered_policies(kind=None)) == [
            "group:grp:member:m2[prompt]",
            "group:other[prompt]",
        ]


class TestTheDeclaredPolicy:
    """What the file declares for a scope, read beneath a stored policy (#2331)."""

    def test_it_is_the_files_policy_under_a_stored_one(self) -> None:
        resolver = ToolAccessResolver()
        staged = ToolAccessResolver()
        declared = ToolAccessPolicy(deny_list=("internal_*",), approval_list=("refund_*",))
        staged.set_mcp_server_policy("srv", declared)
        resolver.adopt_config_policies(staged, replace=True)
        resolver.set_stored_policy("provider", "srv", ToolAccessPolicy(allow_list=("*",)))

        assert resolver.declared_policy("provider", "srv") == declared
        assert resolver.declared_policy("mcp_server", "srv") == declared

    def test_a_scope_the_file_does_not_declare_has_none(self) -> None:
        resolver = ToolAccessResolver()
        resolver.set_stored_policy("provider", "srv", ToolAccessPolicy(deny_list=("x",)))

        assert resolver.declared_policy("provider", "srv") is None
        assert resolver.declared_policy("group", "g") is None
        assert resolver.declared_policy("not-a-scope", "srv") is None
