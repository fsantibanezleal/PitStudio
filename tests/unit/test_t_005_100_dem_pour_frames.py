"""T-005-100 - FR-005-58: the DEM funnel pour records particle frames without changing the trajectory.

Oracles: (1) the recording is passive, so a run with frames every chunk, a run with frames every second chunk and a run that
records no frame in the window end on the same final state (a hand-checkable equality of arrays); (2) a frame of the sparse run
is the frame of the dense run at the same chunk (the dense run is the solver state at every chunk); (3) the frame times are the
multiples k x chunks x steps x time step (arithmetic on the declared step); (4) `alive` is a count of fed particles: it never
decreases, is 1 for every particle in the last frame, and a particle not yet fed holds its feed position; (5) the shards pass the
replay check of FR-016-43 and their length is frames x items x 4 channels x 2.

Expected public API (module `pitstudio_studio.physics.dem.pour_frames`):

    run_pour(n, device, *, seed, frame_every_chunks, chunk=500, t_min=1.0, t_max=60.0, guard=None) -> PourRun
        The repose protocol of FR-005-13 (funnel of 5 diameters, batches fed above the resting heap, settled when the p99 speed
        is under 0.01 m/s) at a CPU or CUDA device, recording a frame every `frame_every_chunks` chunks.
    PourRun: record (dict, with the keys of the repose job), positions (frames, n, 3) float32, alive (frames, n) uint8,
             frame_times_s (frames,), final_positions (n, 3), dt_s, chunk
    pour_replay(run, *, seed, max_payload_bytes=10_000_000) -> Replay   particle shards with channels x, y, z, alive
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))
sys.path.insert(0, str(ROOT / "src"))

from pitstudio.export import replay_shards as rs  # noqa: E402
from pitstudio_studio.physics.dem import pour_frames as pf  # noqa: E402

N = 120
KW = {"seed": 4, "t_min": 0.0, "t_max": 0.12, "chunk": 100}


@pytest.fixture(scope="module")
def dense():
    return pf.run_pour(N, "cpu", frame_every_chunks=1, **KW)


@pytest.fixture(scope="module")
def sparse():
    return pf.run_pour(N, "cpu", frame_every_chunks=2, **KW)


@pytest.fixture(scope="module")
def silent():
    return pf.run_pour(N, "cpu", frame_every_chunks=10_000, **KW)


def test_recording_does_not_change_the_trajectory(dense, sparse, silent):
    assert np.array_equal(dense.final_positions, silent.final_positions)
    assert np.array_equal(sparse.final_positions, silent.final_positions)
    assert dense.record["steps"] == silent.record["steps"]
    assert silent.positions.shape[0] == 0 or silent.positions.shape[0] < sparse.positions.shape[0]


def test_a_sparse_frame_is_the_dense_frame_of_the_same_chunk(dense, sparse):
    assert sparse.positions.shape[0] == dense.positions.shape[0] // 2
    for f in range(sparse.positions.shape[0]):
        assert np.array_equal(sparse.positions[f], dense.positions[2 * f + 1])
        assert np.array_equal(sparse.alive[f], dense.alive[2 * f + 1])


def test_the_last_dense_frame_is_the_final_state(dense):
    assert (dense.record["steps"] - 1) % dense.chunk == 0  # the job takes one step when the first batch is placed
    last = dense.positions[-1].astype(np.float64)
    assert np.abs(last - dense.final_positions).max() < 1.0e-6  # float32 frames against the float64 solver state, metres
    assert dense.alive[-1].all()


def test_frame_times_are_multiples_of_the_chunk_time(dense, sparse):
    step = dense.chunk * dense.dt_s
    assert np.allclose(dense.frame_times_s, step * np.arange(1, dense.positions.shape[0] + 1), rtol=1e-12)
    assert np.allclose(sparse.frame_times_s, 2 * step * np.arange(1, sparse.positions.shape[0] + 1), rtol=1e-12)


def test_alive_counts_fed_particles_and_unfed_ones_hold_their_feed_position(dense):
    counts = dense.alive.sum(axis=1)
    assert (np.diff(counts) >= 0).all() and counts[-1] == N and counts[0] < N
    assert (np.diff(dense.alive.astype(int), axis=0) >= 0).all()  # a particle never goes back to unfed
    unfed_first = np.where(dense.alive[0] == 0)[0]
    assert unfed_first.size > 0
    for i in unfed_first[:10]:
        rows = dense.alive[:, i] == 0
        assert np.array_equal(dense.positions[rows, i], np.repeat(dense.positions[rows, i][:1], rows.sum(), axis=0))
    # the feed positions are above the plate at z = 0 and inside the funnel of 5 diameters
    z = dense.positions[0, unfed_first, 2]
    assert (z > 0).all()
    assert (np.hypot(dense.positions[0, unfed_first, 0], dense.positions[0, unfed_first, 1]) <= 0.05 + 1.0e-3).all()


def test_the_record_carries_the_repose_job_keys_and_conserves_mass(dense):
    rec = dense.record
    for key in ("n", "device", "status", "repose_deg", "steps", "sim_time_s", "mass_conserved", "finite", "batches", "heap_height_d"):
        assert key in rec
    assert rec["n"] == N and rec["device"] == "cpu" and rec["finite"] and rec["mass_conserved"]


def test_the_replay_passes_the_check_and_has_the_declared_length(sparse):
    rep = pf.pour_replay(sparse, seed=4)
    rs.check_replay(rep.manifest, rep.shards)
    frames = sparse.positions.shape[0]
    assert sum(len(p) for _, p in rep.shards) == frames * N * 4 * 2
    assert rep.manifest["kind"] == "particle" and rep.manifest["items"] == N and rep.manifest["frames"] == frames
    names = [c["name"] for c in rep.shards[0][0]["channels"]]
    assert names == ["x", "y", "z", "alive"]
    assert abs(rep.manifest["fps"] - 1.0 / (2 * sparse.chunk * sparse.dt_s)) < 1.0e-9 * rep.manifest["fps"]
    dec = rs.decode_item_shard(*rep.shards[0])
    assert np.abs(dec[:, :, 3] - sparse.alive[: dec.shape[0]]).max() < 1.0e-9


def test_the_replay_splits_into_shards_of_the_limit(sparse):
    rep = pf.pour_replay(sparse, seed=4, max_payload_bytes=N * 4 * 2 * 7)
    assert len(rep.shards) == -(-sparse.positions.shape[0] // 7)
    assert all(len(p) <= N * 4 * 2 * 7 for _, p in rep.shards)
    rs.check_replay(rep.manifest, rep.shards)


def test_hostile_arguments_are_refused():
    with pytest.raises(ValueError):
        pf.run_pour(0, "cpu", frame_every_chunks=1, **KW)
    with pytest.raises(ValueError):
        pf.run_pour(N, "cpu", frame_every_chunks=0, **KW)
