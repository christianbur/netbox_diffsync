from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import GlobalConfig, load_global_config
from .commit_queue import build_commit_queue, summarize_changes
from .context import SyncContext
from .netbox.model.dependency import build_dependency_order
from .diffplan import build_diff_plan
from .netbox.model.manifest import build_effective_manifest, reduce_manifest_for_kinds
from .netbox import apply_commit_queue, load_netbox_snapshot
from .pipeline import Pipeline
from .registry import PluginRegistry
from .repository import SourceRepository
from .schema import discover_dynamic_kind_endpoints, discover_dynamic_kind_schemas, get_dynamic_schema_report
from .state import load_snapshot, save_snapshot


class SyncEngine:
    """Main sync engine entry point for Ansible and local runs."""

    def __init__(self, project_root: Path, global_config_path: Path) -> None:
        self.project_root = project_root
        self.global_config_path = global_config_path

    def run(self, *, selected_sources: Optional[Iterable[str]] = None, dry_run: bool = False) -> Dict[str, Any]:
        cfg: GlobalConfig = load_global_config(self.global_config_path)
        run_id = str(uuid.uuid4())
        run_paths = _resolve_run_paths(cfg=cfg, project_root=self.project_root, run_id=run_id)

        for path in run_paths.values():
            path.mkdir(parents=True, exist_ok=True)

        logger = _build_logger(cfg, log_file=run_paths["logs_dir"] / "engine.log")

        context = SyncContext.create(
            run_id=run_id,
            dry_run=dry_run,
            runtime_dir=str(run_paths["runtime_dir"]),
            run_dir=str(run_paths["run_dir"]),
            logs_dir=str(run_paths["logs_dir"]),
            generated_models_dir=str(run_paths["generated_models_dir"]),
            generated_adapters_dir=str(run_paths["generated_adapters_dir"]),
            logger=logger,
        )

        registry = PluginRegistry(self.project_root / "import_ansible" / "roles")
        plugins = registry.discover()

        selected = {s.strip() for s in selected_sources or [] if s and s.strip()}
        if selected:
            logger.info("Source selection active: %s", sorted(selected))
            plugins = [p for p in plugins if p.directory_name in selected or p.config.tag in selected]

        enabled_plugins = [p for p in plugins if p.config.enabled]
        logger.info(
            "Plugin discovery complete: discovered=%s enabled=%s",
            len(plugins),
            len(enabled_plugins),
        )
        if not enabled_plugins:
            return {
                "changed": False,
                "run_id": context.run_id,
                "message": "No enabled sources found",
                "sources_discovered": [p.directory_name for p in plugins],
                "source_reports": [],
                "repository_count": 0,
                "dry_run": dry_run,
            }

        repository = SourceRepository()
        manifest = build_effective_manifest(netbox_config=cfg.netbox, logger=logger)
        logger.info("Dynamic manifest discovered kinds: %s", len(manifest))

        selected_manifest_kinds: List[str] = []
        for plugin in enabled_plugins:
            selected_manifest_kinds.extend(plugin.config.provides or [])

        manifest = reduce_manifest_for_kinds(manifest=manifest, selected_kinds=selected_manifest_kinds)
        logger.info("Effective manifest kinds after reduction: %s", len(manifest))
        requested_kinds = sorted({str(kind).strip() for kind in selected_manifest_kinds if str(kind).strip()})
        logger.info("Requested kinds from active sources: %s", requested_kinds)
        missing_kinds = sorted(kind for kind in requested_kinds if kind not in manifest)
        if requested_kinds and not manifest:
            raise RuntimeError(
                "Dynamic NetBox manifest discovery returned no kinds. "
                "Check netbox.url/netbox.token and API access to object-types/OpenAPI. "
                f"Requested source kinds: {requested_kinds}"
            )
        if missing_kinds:
            raise RuntimeError(
                "Dynamic NetBox manifest discovery did not resolve all active source kinds. "
                f"Missing kinds: {missing_kinds}. Requested source kinds: {requested_kinds}"
            )
        kind_endpoints = discover_dynamic_kind_endpoints(netbox_config=cfg.netbox, logger=logger)
        kind_schemas = discover_dynamic_kind_schemas(netbox_config=cfg.netbox, logger=logger)
        logger.info(
            "Dynamic discovery summary: endpoints=%s schemas=%s",
            len(kind_endpoints),
            len(kind_schemas),
        )
        generated_files = _write_generated_artifacts(
            context=context,
            manifest=manifest,
            kind_endpoints=kind_endpoints,
            kind_schemas=kind_schemas,
        )
        schema_report = get_dynamic_schema_report(netbox_config=cfg.netbox)
        previous_snapshot = load_snapshot(context.runtime_dir)
        previous_snapshot_count = len(previous_snapshot)
        previous_snapshot_relevant = [obj for obj in previous_snapshot if obj.kind in manifest]
        seeded_from_previous = repository.seed_missing_from_previous(previous_snapshot_relevant)
        pipeline = Pipeline(repository=repository, manifest=manifest)

        source_reports: List[Dict[str, Any]] = []
        active_source_tags = {p.config.tag for p in enabled_plugins}
        for plugin in enabled_plugins:
            context.logger.info("Run source %s (tag=%s)", plugin.directory_name, plugin.config.tag)
            report = pipeline.run_source(plugin, context)
            source_reports.append(report)

        source_unlink_count = repository.remove_source_ownership(active_source_tags, import_date=context.import_date)
        tombstone_marked = repository.mark_tombstone_when_unowned(import_date=context.import_date)
        dependency_order = build_dependency_order(repository.kinds(), manifest)

        destination_notes: List[str] = []
        destination_source = "snapshot"
        destination_objects = previous_snapshot
        preload_kinds = sorted(kind for kind in requested_kinds if kind in manifest)
        if not preload_kinds:
            preload_kinds = sorted(manifest.keys())
            destination_notes.append(
                "NetBox preload fallback to manifest kinds because active sources did not declare provides-kinds."
            )
        else:
            destination_notes.append(f"NetBox preload kinds from active source provides: {preload_kinds}")

        logger.info("NetBox preload kinds: %s", preload_kinds)
        logger.info("NetBox preload started")
        netbox_objects, netbox_notes = load_netbox_snapshot(
            netbox_config=cfg.netbox,
            required_kinds=preload_kinds,
            logger=context.logger,
            default_source_tags=active_source_tags,
        )
        logger.info("NetBox preload finished: objects=%s", len(netbox_objects))
        destination_notes.extend(netbox_notes)
        if netbox_objects:
            destination_source = "netbox"
            destination_objects = netbox_objects

        delete_mode = str((cfg.lifecycle or {}).get("delete_mode", "tombstone_only"))
        diff_plan = build_diff_plan(
            source_objects=list(repository.all()),
            previous_objects=destination_objects,
            manifest=manifest,
            kind_schemas=kind_schemas,
            delete_mode=delete_mode,
            active_source_tags=active_source_tags,
        )
        logger.info(
            "Diff plan summary: create=%s update=%s tombstone=%s delete=%s",
            diff_plan.summary.get("create", 0),
            diff_plan.summary.get("update", 0),
            diff_plan.summary.get("tombstone", 0),
            diff_plan.summary.get("delete", 0),
        )

        planned_changes = build_commit_queue(
            source_objects=list(repository.all()),
            destination_objects=destination_objects,
            dependency_order=dependency_order,
            delete_mode=delete_mode,
            active_source_tags=active_source_tags,
        )
        commit_summary = summarize_changes(planned_changes)
        commit_preview = [
            {"operation": c.operation, "kind": c.kind, "key": c.key}
            for c in planned_changes[:100]
        ]

        commit_apply = apply_commit_queue(
            netbox_config=cfg.netbox,
            changes=planned_changes,
            source_objects=list(repository.all()),
            dry_run=dry_run,
            logger=context.logger,
        )
        logger.info(
            "Commit apply summary: attempted=%s applied=%s details=%s",
            commit_apply.attempted,
            commit_apply.applied,
            commit_apply.summary,
        )

        snapshot_written = ""
        if not dry_run:
            snapshot_written = str(save_snapshot(context.runtime_dir, list(repository.all())))

        return {
            "changed": False,
            "run_id": context.run_id,
            "message": "Engine run complete (repository + dependency + diff plan)",
            "sources_discovered": [p.directory_name for p in plugins],
            "sources_enabled": [p.directory_name for p in enabled_plugins],
            "effective_manifest_kinds": sorted(manifest.keys()),
            "dynamic_schema_report": schema_report,
            "source_reports": source_reports,
            "repository_count": repository.count(),
            "repository_count_by_kind": repository.count_by_kind(),
            "dependency_order": dependency_order,
            "previous_snapshot_count": previous_snapshot_count,
            "seeded_from_previous": seeded_from_previous,
            "source_unlink_count": source_unlink_count,
            "tombstone_marked": tombstone_marked,
            "delete_mode": delete_mode,
            "destination_source": destination_source,
            "destination_count": len(destination_objects),
            "destination_notes": destination_notes,
            "diff_plan_mode": diff_plan.mode,
            "diff_plan_summary": diff_plan.summary,
            "diff_plan_by_kind": diff_plan.by_kind,
            "diff_plan_notes": diff_plan.notes,
            "commit_queue_summary": commit_summary,
            "commit_queue_total": len(planned_changes),
            "commit_queue_preview": commit_preview,
            "commit_apply_attempted": commit_apply.attempted,
            "commit_apply_applied": commit_apply.applied,
            "commit_apply_summary": commit_apply.summary,
            "commit_apply_notes": commit_apply.notes,
            "snapshot_written": snapshot_written,
            "runtime_dir": context.runtime_dir,
            "run_dir": context.run_dir,
            "logs_dir": context.logs_dir,
            "generated_models_dir": context.generated_models_dir,
            "generated_adapters_dir": context.generated_adapters_dir,
            "generated_artifacts": generated_files,
            "dry_run": dry_run,
        }


def _build_logger(cfg: GlobalConfig, log_file: Optional[Path] = None) -> logging.Logger:
    logger = logging.getLogger("netbox_sync_engine")
    level_name = str((cfg.logging or {}).get("level", "INFO")).upper()
    logger.setLevel(getattr(logging, level_name, logging.INFO))

    has_stream = any(isinstance(handler, logging.StreamHandler) for handler in logger.handlers)
    if not has_stream:
        handler = logging.StreamHandler()
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file_abs = log_file.resolve()
        has_same_file = any(
            isinstance(handler, logging.FileHandler)
            and Path(getattr(handler, "baseFilename", "")).resolve() == log_file_abs
            for handler in logger.handlers
            if getattr(handler, "baseFilename", None)
        )
        if not has_same_file:
            file_handler = logging.FileHandler(log_file_abs, encoding="utf-8")
            formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

    return logger


def _resolve_run_paths(*, cfg: GlobalConfig, project_root: Path, run_id: str) -> Dict[str, Path]:
    workdir_cfg = cfg.workdir or {}

    root_value = str(workdir_cfg.get("root") or "").strip()
    if root_value:
        root_dir = _resolve_path(Path(root_value), base=project_root)
    else:
        root_dir = _resolve_path(Path(cfg.runtime_dir), base=project_root).parent

    runtime_value = str(workdir_cfg.get("runtime_dir") or "runtime").strip()
    runtime_dir = _resolve_path(Path(runtime_value), base=root_dir)

    runs_value = str(workdir_cfg.get("run_dir") or "runs").strip()
    runs_base = _resolve_path(Path(runs_value), base=root_dir)
    run_dir = runs_base / run_id

    logs_value = str(workdir_cfg.get("logs_dir") or "logs").strip()
    logs_dir = _resolve_path(Path(logs_value), base=run_dir)

    models_value = str(workdir_cfg.get("generated_models_dir") or "core/netbox/model").strip()
    generated_models_dir = _resolve_path(Path(models_value), base=run_dir)

    adapters_value = str(workdir_cfg.get("generated_adapters_dir") or "core/netbox/adapter").strip()
    generated_adapters_dir = _resolve_path(Path(adapters_value), base=run_dir)

    return {
        "root_dir": root_dir,
        "runtime_dir": runtime_dir,
        "runs_base": runs_base,
        "run_dir": run_dir,
        "logs_dir": logs_dir,
        "generated_models_dir": generated_models_dir,
        "generated_adapters_dir": generated_adapters_dir,
    }


def _resolve_path(path: Path, *, base: Path) -> Path:
    if path.is_absolute():
        return path
    return (base / path).resolve()


def _write_generated_artifacts(
    *,
    context: SyncContext,
    manifest: Dict[str, Any],
    kind_endpoints: Dict[str, Dict[str, str]],
    kind_schemas: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    models_dir = Path(context.generated_models_dir)
    adapters_dir = Path(context.generated_adapters_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    adapters_dir.mkdir(parents=True, exist_ok=True)

    models_file = models_dir / "diffsync_models.json"
    adapters_file = adapters_dir / "pynetbox_adapter_map.json"

    models_payload = {
        "run_id": context.run_id,
        "generated_at": context.import_date,
        "model_count": len(manifest),
        "models": [
            {
                "kind": kind,
                "key_fields": list(entry.key_fields),
                "children": dict(entry.children or {}),
                "required_refs": list(entry.required_refs or []),
                "optional_refs": list(entry.optional_refs or []),
                "schema_name": (kind_schemas.get(kind) or {}).get("schema_name"),
                "schema_attributes": (kind_schemas.get(kind) or {}).get("diffsync_attributes", []),
            }
            for kind, entry in sorted(manifest.items())
        ],
    }

    adapters_payload = {
        "run_id": context.run_id,
        "generated_at": context.import_date,
        "adapter": "pynetbox",
        "resolution": "dynamic_via_pynetbox",
        "kinds": [
            {
                "kind": kind,
                "endpoint": (kind_endpoints.get(kind) or {}).get("pynetbox_path"),
                "rest_api_endpoint": (kind_endpoints.get(kind) or {}).get("rest_api_endpoint"),
                "supported": kind in kind_endpoints,
            }
            for kind in sorted(manifest.keys())
        ],
    }

    models_file.write_text(json.dumps(models_payload, ensure_ascii=True, indent=2), encoding="utf-8")
    adapters_file.write_text(json.dumps(adapters_payload, ensure_ascii=True, indent=2), encoding="utf-8")

    return {
        "diffsync_models": str(models_file),
        "pynetbox_adapter_map": str(adapters_file),
    }
