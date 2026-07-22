from __future__ import annotations

import unittest

from core.base.model import CanonicalObject
from core.repository.memory import SourceRepository, TOMBSTONE_SOURCE_TAG


class TestSourceRepositoryTombstones(unittest.TestCase):
    def test_seed_missing_from_previous_skips_tombstones(self) -> None:
        repository = SourceRepository()

        added = repository.seed_missing_from_previous(
            [
                CanonicalObject(
                    kind="Prefix",
                    key="10.0.0.0/24",
                    attributes={"prefix": "10.0.0.0/24"},
                    sources={TOMBSTONE_SOURCE_TAG},
                    tombstone=True,
                ),
                CanonicalObject(
                    kind="Prefix",
                    key="10.0.1.0/24",
                    attributes={"prefix": "10.0.1.0/24"},
                    sources={"zscaler-01"},
                    tombstone=False,
                ),
            ]
        )

        self.assertEqual(added, 1)
        self.assertEqual(repository.count(), 1)
        only = next(iter(repository.all()))
        self.assertEqual(only.key, "10.0.1.0/24")
