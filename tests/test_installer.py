"""Install/upgrade/rollback checks use disposable config directories only."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = next(p for p in (PROJECT / "install-hcp01.sh", PROJECT.parents[1] / "install-hcp01.sh") if p.is_file())


@pytest.fixture
def installation(tmp_path):
    source = tmp_path / "source"
    component = source / "custom_components/qubo_hcp01"
    shutil.copytree(PROJECT / "custom_components/qubo_hcp01", component, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    config = tmp_path / "ha config"
    config.mkdir()
    (config / "configuration.yaml").write_text("default_config:\n")
    (config / ".storage").mkdir()
    (config / ".storage/core.config_entries").write_text("private-test-settings")
    return source, component, config


def install(source, config, **extra):
    env = {**os.environ, "QUBO_SOURCE_DIR": str(source), **extra}
    return subprocess.run(["sh", str(SCRIPT), str(config)], env=env, capture_output=True, text=True, timeout=20)


def assert_config_preserved(config):
    assert (config / "configuration.yaml").read_text() == "default_config:\n"
    assert (config / ".storage/core.config_entries").read_text() == "private-test-settings"


def test_installer_initial_install_and_upgrade_backup(installation):
    source, component, config = installation
    result = install(source, config)
    assert result.returncode == 0, result.stderr
    target = config / "custom_components/qubo_hcp01"
    assert json.loads((target / "manifest.json").read_text())["domain"] == "qubo_hcp01"
    assert (target / "media.py").is_file()
    (target / "obsolete-marker").write_text("old-code")
    result = install(source, config)
    assert result.returncode == 0, result.stderr
    assert not (target / "obsolete-marker").exists()
    assert next((config / "qubo_hcp01_backups").rglob("obsolete-marker")).read_text() == "old-code"
    assert not list((config / "custom_components").glob(".qubo_hcp01-stage.*"))
    assert_config_preserved(config)


@pytest.mark.parametrize("missing", ["media.py", "video_constants.py", "media_library.py", "recordings.py", "relay.py"])
def test_invalid_source_leaves_existing_integration_intact(installation, missing):
    source, component, config = installation
    target = config / "custom_components/qubo_hcp01"
    target.mkdir(parents=True)
    (target / "marker").write_text("keep")
    (component / missing).unlink()
    result = install(source, config)
    assert result.returncode != 0
    assert (target / "marker").read_text() == "keep"
    assert not (config / "qubo_hcp01_backups").exists()
    assert_config_preserved(config)


def test_wrong_domain_is_rejected(installation):
    source, component, config = installation
    (component / "manifest.json").write_text('{"domain":"another_integration","version":"1"}')
    assert install(source, config).returncode != 0
    assert not (config / "custom_components/qubo_hcp01").exists()


def test_activation_failure_rolls_back_old_component(installation, tmp_path):
    source, component, config = installation
    target = config / "custom_components/qubo_hcp01"
    target.mkdir(parents=True)
    (target / "marker").write_text("old-code")
    tools = tmp_path / "bin"
    tools.mkdir()
    real_mv = shutil.which("mv")
    stub = tools / "mv"
    stub.write_text('#!/bin/sh\ncase "$1" in */.qubo_hcp01-stage.*) exit 1 ;; esac\nexec "' + real_mv + '" "$@"\n')
    stub.chmod(0o755)
    result = install(source, config, PATH=str(tools) + os.pathsep + os.environ["PATH"])
    assert result.returncode != 0
    assert (target / "marker").read_text() == "old-code"
    assert not list((config / "custom_components").glob(".qubo_hcp01-stage.*"))
    assert_config_preserved(config)


def test_symlinked_target_is_rejected(installation, tmp_path):
    source, component, config = installation
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "marker").write_text("keep")
    (config / "custom_components").mkdir()
    (config / "custom_components/qubo_hcp01").symlink_to(foreign, target_is_directory=True)
    assert install(source, config).returncode != 0
    assert (foreign / "marker").read_text() == "keep"


@pytest.mark.parametrize("layout", [
    "custom_components/qubo_hcp01",
    "experiments/hcp01/custom_components/qubo_hcp01",
])
@pytest.mark.parametrize("requested_ref", [None, "reviewed-ref"])
def test_installer_download_supports_repo_layouts_and_selected_ref(installation, tmp_path, layout, requested_ref):
    source, component, config = installation
    archive = tmp_path / "source.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(component, arcname=f"git-ref-root/{layout}")
    tools = tmp_path / "bin"
    tools.mkdir()
    stub = tools / "curl"
    stub.write_text('''#!/bin/sh
for argument do
  case "$argument" in
    https://codeload.github.com/*) printf '%s\\n' "$argument" > "$QUBO_TEST_URL" ;;
  esac
done
while [ "$#" -gt 0 ]; do
  case "$1" in -o) shift; cp "$QUBO_TEST_ARCHIVE" "$1"; exit 0 ;; esac
  shift
done
exit 2
''')
    stub.chmod(0o755)
    requested_url = tmp_path / "requested-url"
    env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"], "QUBO_TEST_ARCHIVE": str(archive), "QUBO_TEST_URL": str(requested_url)}
    env.pop("QUBO_SOURCE_DIR", None)
    env.pop("QUBO_REF", None)
    if requested_ref is not None:
        env["QUBO_REF"] = requested_ref
    result = subprocess.run(["sh", str(SCRIPT), str(config)], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert requested_url.read_text().strip() == f"https://codeload.github.com/AryanKedare/HA-Qubo-HCP01/tar.gz/{requested_ref or 'master'}"
    assert (config / "custom_components/qubo_hcp01/media.py").is_file()
    assert_config_preserved(config)
