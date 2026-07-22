from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict


@dataclass
class SyncContext:
    """Run wide context passed to all components."""

    run_id: str
    import_date: str
    dry_run: bool
    runtime_dir: str
    run_dir: str
    logs_dir: str
    generated_models_dir: str
    generated_adapters_dir: str
    logger: Any
    data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        run_id: str,
        dry_run: bool,
        runtime_dir: str,
        run_dir: str,
        logs_dir: str,
        generated_models_dir: str,
        generated_adapters_dir: str,
        logger: Any,
    ) -> "SyncContext":
        import_date = datetime.now().astimezone().isoformat(timespec="seconds")
        return cls(
            run_id=run_id,
            import_date=import_date,
            dry_run=dry_run,
            runtime_dir=runtime_dir,
            run_dir=run_dir,
            logs_dir=logs_dir,
            generated_models_dir=generated_models_dir,
            generated_adapters_dir=generated_adapters_dir,
            logger=logger,
        )
