import random

from tooling.agent_harness.policy import (
    ALL_OBLIGATIONS,
    FORBIDDEN_PACKAGE_MANAGER_FILES,
    Obligation,
    compose_obligations,
    forbidden_package_manager_paths,
)


def test_compose_obligations_is_strictly_monotonic():
    pool = [
        "docs/README.md",
        "docs/db-and-domains.md",
        "docs/plans/lessons/L-01.md",
        "apps/web/src/router.tsx",
        "apps/backend/src/goalx_backend/api/bets.py",
        "apps/backend/src/goalx_backend/modelling/xg_dc.py",
        "apps/backend/tests/unit/test_demo.py",
        "contracts/openapi/v1.json",
        "tooling/agent_harness/policy.py",
        ".agents/skills/goalx-pit-salestop/SKILL.md",
        "pyproject.toml",
        "unknown/file.xyz",
    ]
    rng = random.Random(42)
    for _ in range(40):
        left = rng.sample(pool, k=rng.randint(0, 5))
        right = rng.sample(pool, k=rng.randint(0, 5))
        p_left = compose_obligations(left).obligations
        p_right = compose_obligations(right).obligations
        p_union = compose_obligations([*left, *right]).obligations
        assert p_union == p_left | p_right


def test_docs_only_fast_path_skips_e2e_and_root_config_fails_closed():
    docs = compose_obligations(["docs/README.md", "README.md"])
    assert docs.obligations == frozenset({Obligation.HARNESS_VALIDATE})
    assert not docs.includes(Obligation.WEB_E2E)

    api = compose_obligations(["apps/backend/src/goalx_backend/api/v1.py"])
    assert api.includes(Obligation.API_CONTRACT)
    assert api.includes(Obligation.WEB_E2E)

    schema_doc = compose_obligations(["docs/db-and-domains.md"])
    assert schema_doc.includes(Obligation.BACKEND_TESTS)

    root = compose_obligations(["pnpm-lock.yaml"])
    assert root.obligations == ALL_OBLIGATIONS

    unknown = compose_obligations(["mystery.bin"])
    assert Obligation.BACKEND_TESTS in unknown.obligations
    assert Obligation.WEB_BUILD in unknown.obligations


def test_forbidden_package_manager_detection(tmp_path):
    assert forbidden_package_manager_paths(tmp_path) == []
    bun_lock = tmp_path / FORBIDDEN_PACKAGE_MANAGER_FILES[0]
    bun_lock.write_text("", "utf-8")
    assert forbidden_package_manager_paths(tmp_path) == ["bun.lock"]


def test_traversal_normalization_and_harness_and_doc_evidence_obligations():
    escaped = compose_obligations(["docs/../apps/backend/src/goalx_backend/api/v1.py"])
    assert Obligation.API_CONTRACT in escaped.obligations
    assert Obligation.BACKEND_QUALITY in escaped.obligations

    product = compose_obligations(["apps/web/PRODUCT.md"])
    assert Obligation.HARNESS_VALIDATE in product.obligations

    harness = compose_obligations(["tooling/agent_harness/policy.py"])
    assert Obligation.BACKEND_QUALITY in harness.obligations
    assert Obligation.BACKEND_TYPES in harness.obligations

    e66 = compose_obligations(
        ["docs/plans/feature-mining-20261115/reports/35-e66-europa.md"]
    )
    assert Obligation.BACKEND_TESTS in e66.obligations
