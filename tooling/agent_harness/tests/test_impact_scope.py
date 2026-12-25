from tooling.agent_harness.impact_scope import select_impact_scope


def _seed_mini_repo(root):
    (root / "tach.toml").write_text(
        """
[[modules]]
path = "goalx_backend.data"
depends_on = []

[[modules]]
path = "goalx_backend.modelling"
depends_on = ["goalx_backend.data"]
""".strip()
        + "\n",
        "utf-8",
    )
    (root / "apps/backend/src/goalx_backend/data").mkdir(parents=True)
    (root / "apps/backend/src/goalx_backend/modelling").mkdir(parents=True)
    (root / "apps/backend/tests/unit").mkdir(parents=True)
    (root / "apps/backend/src/goalx_backend/data/loader.py").write_text(
        "X = 1\n", "utf-8"
    )
    (root / "apps/backend/src/goalx_backend/modelling/dc.py").write_text(
        "Y = 2\n", "utf-8"
    )
    (root / "apps/backend/tests/unit/test_model.py").write_text(
        "from goalx_backend.modelling.dc import Y\n", "utf-8"
    )
    (root / "apps/backend/tests/unit/test_unrelated.py").write_text(
        "def test_ok(): assert True\n", "utf-8"
    )


def test_tach_reverse_closure_and_cache_lifecycle(tmp_path):
    _seed_mini_repo(tmp_path)
    first = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"]
    )
    assert not first.full_backend
    assert not first.cache_hit
    assert first.backend_tests == ("apps/backend/tests/unit/test_model.py",)

    second = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"]
    )
    assert second.cache_hit
    assert second.backend_tests == first.backend_tests

    # Changing tach.toml invalidates the content-addressed cache key.
    (tmp_path / "tach.toml").write_text(
        (tmp_path / "tach.toml").read_text("utf-8") + "# bump\n", "utf-8"
    )
    third = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"]
    )
    assert not third.cache_hit


def test_full_suite_fallback_on_migrations_and_corrupt_tach(tmp_path):
    _seed_mini_repo(tmp_path)
    mig = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/migrations.py"]
    )
    assert mig.full_backend
    assert mig.full_web

    (tmp_path / "tach.toml").write_text("not valid toml = [", "utf-8")
    broken = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"], use_cache=False
    )
    assert broken.full_backend


def test_cache_invalidation_corrupt_cache_and_dynamic_web_imports(tmp_path):
    _seed_mini_repo(tmp_path)
    first = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"]
    )
    assert not first.cache_hit
    (tmp_path / "apps/backend/tests/unit/test_new_loader.py").write_text(
        "from goalx_backend.data import loader\n", "utf-8"
    )
    refreshed = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"]
    )
    assert not refreshed.cache_hit
    assert "apps/backend/tests/unit/test_new_loader.py" in refreshed.backend_tests

    cache_file = tmp_path / ".scratch/harness-cache/impact_scope.json"
    cache_file.write_text("{corrupt", "utf-8")
    recovered = select_impact_scope(
        tmp_path, ["apps/backend/src/goalx_backend/data/loader.py"]
    )
    assert not recovered.full_backend

    (tmp_path / "apps/web/src/pages").mkdir(parents=True)
    (tmp_path / "apps/web/src/pages/desk.tsx").write_text(
        "export const Desk = () => null;\n", "utf-8"
    )
    (tmp_path / "apps/web/src/pages/desk.test.tsx").write_text(
        'const m = () => import("./desk");\n// import "./ghost";\n', "utf-8"
    )
    web_scope = select_impact_scope(tmp_path, ["apps/web/src/pages/desk.tsx"])
    assert not web_scope.full_web
    assert web_scope.web_tests == ("apps/web/src/pages/desk.test.tsx",)
