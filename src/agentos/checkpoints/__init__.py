"""File checkpoints: shadow-git snapshots of the workspace taken before mutating tool calls."""

from agentos.checkpoints.service import TurnCheckpointer
from agentos.checkpoints.store import (
    Checkpoint,
    CheckpointError,
    CheckpointPolicy,
    CheckpointStore,
    FileChange,
    RestoreResult,
    list_checkpoints,
    prune_all,
)

__all__ = [
    "Checkpoint",
    "CheckpointError",
    "CheckpointPolicy",
    "CheckpointStore",
    "FileChange",
    "RestoreResult",
    "TurnCheckpointer",
    "list_checkpoints",
    "prune_all",
]
