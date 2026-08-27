"""Content-hash identity (§4.9) and the storage keys it feeds.

The chapter id is the deduplication mechanism AND a shared-cache key,
so what these tests pin is not cosmetic: determinism is what makes two
people's identical uploads collapse to one job, order-sensitivity is
what keeps page order part of the chapter's identity, and the 32-hex
length is the collision margin that keeps a shared cache unforgeable.
"""

from __future__ import annotations

import hashlib

from svr_api.jobs import keys
from svr_api.jobs.ids import chapter_id_for

_H1 = hashlib.sha256(b"page-1").hexdigest()
_H2 = hashlib.sha256(b"page-2").hexdigest()


class TestChapterIdFor:
    def test_deterministic_across_calls(self):
        assert chapter_id_for([_H1, _H2]) == chapter_id_for([_H1, _H2])

    def test_page_order_changes_the_id(self):
        assert chapter_id_for([_H1, _H2]) != chapter_id_for([_H2, _H1])

    def test_any_page_change_changes_the_id(self):
        assert chapter_id_for([_H1]) != chapter_id_for([_H2])
        assert chapter_id_for([_H1]) != chapter_id_for([_H1, _H1])

    def test_hash_normalisation(self):
        # Clients disagree about hex case; identity must not.
        assert chapter_id_for([_H1.upper()]) == chapter_id_for([_H1])
        assert chapter_id_for([f" {_H1} "]) == chapter_id_for([_H1])

    def test_shape_is_32_lowercase_hex(self):
        job_id = chapter_id_for([_H1])
        assert len(job_id) == 32
        assert job_id == job_id.lower()
        int(job_id, 16)  # raises if not hex


class TestNewKeys:
    def test_uploads_live_outside_the_job_prefix(self):
        # Deleting uploads/{id}/ must not touch jobs/{id}/ artifacts,
        # and sweeping a job must not be assumed to remove page bytes.
        assert keys.upload_prefix("abc") == "uploads/abc/"
        assert not keys.upload_prefix("abc").startswith(keys.job_prefix("abc"))

    def test_upload_key_is_prefix_plus_hash(self):
        assert keys.upload_key("abc", _H1) == f"uploads/abc/{_H1}"

    def test_pred_cache_is_namespaced_by_model(self):
        # Same page, different detector or revision: different entry.
        k = keys.pred_cache_key("magi_v2", "step-12000", _H1)
        assert k == f"preds/magi_v2/step-12000/{_H1}.json"
        assert k != keys.pred_cache_key("magi_v2_ultra", "step-12000", _H1)
        assert k != keys.pred_cache_key("magi_v2", "final", _H1)

    def test_pages_manifest_lives_with_the_job(self):
        assert keys.pages_manifest_key("abc") == "jobs/abc/pages.json"
