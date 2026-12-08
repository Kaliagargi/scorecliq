"""Unit tests for Stage 01 actor scoping and tenant-scoped blob storage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import Denied
from scoreclick.storage.blobs import PrivateBlobStorage


class TestScopeActor(unittest.TestCase):
    def setUp(self) -> None:
        self.owner = Actor(
            actor_id="act_owner",
            memberships=(Membership(centre_id="ctr_1", role=Role.OWNER, active=True),),
        )
        self.tutor = Actor(
            actor_id="act_tutor",
            memberships=(Membership(centre_id="ctr_1", role=Role.TUTOR, active=True),),
        )
        self.reviewer = Actor(
            actor_id="act_rev",
            memberships=(Membership(centre_id="ctr_1", role=Role.REVIEWER, active=True),),
        )
        self.inactive_member = Actor(
            actor_id="act_old",
            memberships=(Membership(centre_id="ctr_1", role=Role.TUTOR, active=False),),
        )

    def test_valid_owner_and_tutor_approval_scope(self) -> None:
        owner_scope = scope_actor(self.owner, "ctr_1", Role.TUTOR, action="release")
        self.assertEqual(owner_scope.centre_id, "ctr_1")
        self.assertEqual(owner_scope.granted_role, Role.OWNER)

        tutor_scope = scope_actor(self.tutor, "ctr_1", Role.TUTOR, action="approve")
        self.assertEqual(tutor_scope.granted_role, Role.TUTOR)

    def test_reviewer_cannot_approve_or_release(self) -> None:
        with self.assertRaises(Denied):
            scope_actor(self.reviewer, "ctr_1", Role.REVIEWER, action="approve")
        with self.assertRaises(Denied):
            scope_actor(self.reviewer, "ctr_1", Role.TUTOR)

    def test_cross_centre_and_inactive_memberships_denied(self) -> None:
        with self.assertRaises(Denied):
            scope_actor(self.tutor, "ctr_other", Role.TUTOR)
        with self.assertRaises(Denied):
            scope_actor(self.inactive_member, "ctr_1", Role.TUTOR)
        with self.assertRaises(Denied):
            scope_actor(Actor(actor_id="act_off", active=False, memberships=self.tutor.memberships), "ctr_1", Role.TUTOR)


class TestPrivateBlobStorage(unittest.TestCase):
    def test_scoped_write_read_and_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = PrivateBlobStorage.open(Path(tmp) / "blobs")
            scope = scope_actor(
                Actor("u1", (Membership("ctr_alpha", Role.TUTOR),)),
                "ctr_alpha",
                Role.TUTOR,
            )
            written = storage.write_bytes(scope, "scripts/s1.pdf", b"%PDF-1.4 test")
            self.assertTrue(written.exists())
            self.assertEqual(storage.read_bytes(scope, "scripts/s1.pdf"), b"%PDF-1.4 test")

            with self.assertRaises(Denied):
                storage.read_bytes(scope, "../../centres/ctr_beta/scripts/s1.pdf")
            with self.assertRaises(Denied):
                storage.write_bytes(scope, "/abs/path.txt", b"bad")

    def test_probe_write_read_cleans_up_temp_object(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = PrivateBlobStorage.open(Path(tmp) / "blobs")
            result = storage.probe_write_read("run_abc123")
            self.assertEqual(result.status, "ok")
            health_dir = storage.root / "_healthcheck"
            self.assertEqual(list(health_dir.glob("*")), [])


if __name__ == "__main__":
    unittest.main()
