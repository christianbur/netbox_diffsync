from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List


def run_ansible_fetch(*, source_dir: Path, source_name: str, options: Dict[str, Any], context: Any) -> Any:
    """Execute source role (fetch phase) and read raw.json from runtime dir."""
    runtime_source_dir = Path(context.runtime_dir) / "source_roles" / source_name
    runtime_source_dir.mkdir(parents=True, exist_ok=True)

    import_ansible_root = source_dir.parent.parent
    role_runner_play = import_ansible_root / "playbooks" / "run_source_role.yml"
    raw_file = runtime_source_dir / "raw.json"

    _run_playbook(
        playbook=role_runner_play,
        roles_path=source_dir.parent,
        extra_vars={
            "source_role_name": source_name,
            "source_dir": str(source_dir),
            "source_phase": "fetch",
            "runtime_source_dir": str(runtime_source_dir),
            "raw_file": str(raw_file),
            "source_options": options,
        },
    )

    return _read_json_any(raw_file)


def run_ansible_parse(*, source_dir: Path, source_name: str, raw: Any, options: Dict[str, Any], context: Any) -> List[Dict[str, Any]]:
    """Execute source role (parse phase) and read parsed.json from runtime dir."""
    runtime_source_dir = Path(context.runtime_dir) / "source_roles" / source_name
    runtime_source_dir.mkdir(parents=True, exist_ok=True)

    import_ansible_root = source_dir.parent.parent
    role_runner_play = import_ansible_root / "playbooks" / "run_source_role.yml"
    raw_file = runtime_source_dir / "raw.json"
    parsed_file = runtime_source_dir / "parsed.json"

    raw_file.write_text(json.dumps(raw, ensure_ascii=True, indent=2), encoding="utf-8")

    _run_playbook(
        playbook=role_runner_play,
        roles_path=source_dir.parent,
        extra_vars={
            "source_role_name": source_name,
            "source_dir": str(source_dir),
            "source_phase": "parse",
            "runtime_source_dir": str(runtime_source_dir),
            "raw_file": str(raw_file),
            "parsed_file": str(parsed_file),
            "source_options": options,
        },
    )

    return _read_json_list(parsed_file)


def _run_playbook(*, playbook: Path, roles_path: Path, extra_vars: Dict[str, Any]) -> None:
    if not playbook.exists():
        raise FileNotFoundError(f"Ansible source playbook not found: {playbook}")

    cmd = [
        "ansible-playbook",
        "-i",
        "localhost,",
        "-c",
        "local",
        str(playbook),
        "--extra-vars",
        json.dumps(extra_vars, ensure_ascii=True),
    ]

    env = dict(os.environ)
    env["ANSIBLE_ROLES_PATH"] = str(roles_path)

    result = subprocess.run(cmd, check=False, text=True, capture_output=True, env=env)
    if result.returncode != 0:
        output = "\n".join(
            part.strip()
            for part in [result.stdout, result.stderr]
            if part and part.strip()
        )
        raise RuntimeError(
            f"Ansible source playbook failed ({playbook}, rc={result.returncode}):\n{output}"
        )


def _read_json_any(path: Path) -> Any:
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _read_json_list(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []
