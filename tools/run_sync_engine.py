from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run NetBox sync engine directly")
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--global-config", default="configs/config.yml")
    parser.add_argument("--dry-run", choices=["true", "false"], default="true")
    parser.add_argument("--sources-json", default="[]")
    parser.add_argument("--result-file", required=True)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()

    project_root = Path(args.project_root).resolve()
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    try:
        selected_sources = json.loads(args.sources_json)
        if not isinstance(selected_sources, list):
            raise ValueError("sources-json must decode to a list")

        from core.engine import SyncEngine

        engine = SyncEngine(
            project_root=project_root,
            global_config_path=(project_root / args.global_config),
        )
        result = engine.run(
            selected_sources=[str(item) for item in selected_sources],
            dry_run=(args.dry_run == "true"),
        )
        payload = {"ok": True, "result": result}
        exit_code = 0
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}
        exit_code = 1

    result_file = Path(args.result_file)
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())