from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List

from .ansible_source import run_ansible_fetch, run_ansible_parse
from .config import SourceLocalConfig, load_source_config


@dataclass
class SourcePlugin:
    """One discovered source plugin."""

    directory_name: str
    config_path: Path
    connector_path: Path
    parser_path: Path
    config: SourceLocalConfig
    fetch: Callable[[Dict[str, Any], Any], Any]
    parse: Callable[[Any, Dict[str, Any], Any], List[Dict[str, Any]]]


class PluginRegistry:
    """Auto discovery for import_ansible/roles/<name> source roles."""

    def __init__(self, source_root: Path) -> None:
        self.source_root = source_root

    def discover(self) -> List[SourcePlugin]:
        if not self.source_root.exists():
            return []

        plugins: List[SourcePlugin] = []
        for candidate in sorted(self.source_root.iterdir()):
            if not candidate.is_dir():
                continue

            config_path = candidate / "defaults" / "main.yml"
            if not config_path.exists():
                continue

            local_cfg = load_source_config(config_path, source_dir_name=candidate.name)

            connector_path = candidate / "connect_fetch.py"
            parser_path = candidate / "parse.py"

            if local_cfg.runtime == "ansible":
                main_tasks = candidate / "tasks" / "main.yml"
                fetch_play = candidate / "tasks" / "fetch.yml"
                parse_play = candidate / "tasks" / "parse.yml"
                if not (main_tasks.exists() and fetch_play.exists() and parse_play.exists()):
                    raise ValueError(
                        f"runtime=ansible requires defaults/main.yml, tasks/main.yml, tasks/fetch.yml and tasks/parse.yml in {candidate}"
                    )

                fetch = _build_ansible_fetch(candidate, candidate.name)
                parse = _build_ansible_parse(candidate, candidate.name)
            else:
                if not (connector_path.exists() and parser_path.exists()):
                    continue
                connector_mod = _load_module(connector_path, f"nbsync_connector_{candidate.name}")
                parser_mod = _load_module(parser_path, f"nbsync_parser_{candidate.name}")

                fetch = getattr(connector_mod, "fetch", None)
                parse = getattr(parser_mod, "parse", None)
                if not callable(fetch):
                    raise ValueError(f"Missing callable fetch(config, context) in {connector_path}")
                if not callable(parse):
                    raise ValueError(f"Missing callable parse(raw, config, context) in {parser_path}")

            plugins.append(
                SourcePlugin(
                    directory_name=candidate.name,
                    config_path=config_path,
                    connector_path=connector_path,
                    parser_path=parser_path,
                    config=local_cfg,
                    fetch=fetch,
                    parse=parse,
                )
            )

        return plugins


def _load_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_ansible_fetch(source_dir: Path, source_name: str):
    def _fetch(config: Dict[str, Any], context: Any):
        return run_ansible_fetch(source_dir=source_dir, source_name=source_name, options=config, context=context)

    return _fetch


def _build_ansible_parse(source_dir: Path, source_name: str):
    def _parse(raw: Any, config: Dict[str, Any], context: Any):
        return run_ansible_parse(source_dir=source_dir, source_name=source_name, raw=raw, options=config, context=context)

    return _parse
