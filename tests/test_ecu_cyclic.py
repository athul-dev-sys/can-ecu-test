import pytest

from tests.support import assert_cyclic_frame, assert_intervals, collect_frames


pytestmark = [pytest.mark.cyclic, pytest.mark.ecu]


@pytest.mark.parametrize("frame_id,intervals,period,tolerance,timeout", [
    (0x100, 6, 0.100, 0.040, 1.4),
    (0x200, 4, 0.500, 0.100, 3.2),
], ids=["engine-six-100ms-intervals", "battery-four-500ms-intervals"])
def test_dbc_decode_ranges_and_each_cycle_interval(
    ecu, project_dbc, frame_id, intervals, period, tolerance, timeout,
):
    frames = collect_frames(ecu.bus, frame_id, intervals + 1, timeout)
    for message, _ in frames:
        assert_cyclic_frame(project_dbc, frame_id, message)
    assert_intervals(frames, period, tolerance)
