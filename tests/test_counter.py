from people_counter.counter import LineCounter, ZoneCounter

W, H = 640, 480


def box_at(cx: float, bottom: float, w: float = 40, h: float = 120) -> tuple[float, float, float, float]:
    return (cx - w / 2, bottom - h, cx + w / 2, bottom)


def walk(counter, tid, ys, x=320, t0=0.0, dt=0.1):
    events = []
    for i, y in enumerate(ys):
        c = counter.update(tid, box_at(x, y), t0 + i * dt, W, H)
        if c:
            events.append(c.direction)
    return events


def test_line_down_is_in_up_is_out(make_config):
    cfg = make_config()  # line y=0.5 (240px), neg_to_pos = top->bottom = in
    lc = LineCounter(cfg.counting)
    assert walk(lc, 1, range(150, 350, 10)) == ["in"]
    assert walk(lc, 2, range(350, 150, -10)) == ["out"]
    assert (lc.ins, lc.outs) == (1, 1)


def test_in_direction_can_be_flipped(make_config):
    cfg = make_config(counting__in_direction="pos_to_neg")
    lc = LineCounter(cfg.counting)
    assert walk(lc, 1, range(150, 350, 10)) == ["out"]


def test_jitter_on_line_is_ignored(make_config):
    cfg = make_config(counting__hysteresis_px=8)
    lc = LineCounter(cfg.counting)
    ys = [200, 236, 244, 237, 243, 238, 242, 236]  # wobbles inside the +-8px dead zone
    assert walk(lc, 1, ys) == []
    assert lc.ins == lc.outs == 0


def test_same_track_back_and_forth_respects_cooldown(make_config):
    cfg = make_config(counting__cooldown_s=1.0)
    lc = LineCounter(cfg.counting)
    # crosses down, immediately back up within 0.2 s: second flip ignored by cooldown
    ev = walk(lc, 1, [200, 260, 200], dt=0.1)
    assert ev == ["in"]
    # much later it really leaves
    c = lc.update(1, box_at(320, 300), 5.0, W, H)
    c2 = lc.update(1, box_at(320, 200), 6.5, W, H)
    assert c is None and c2 is not None and c2.direction == "out"


def test_crossing_beside_segment_not_counted(make_config):
    cfg = make_config(counting__line=[[0.0, 0.5], [0.4, 0.5]])  # segment covers left 40 % only
    lc = LineCounter(cfg.counting)
    assert walk(lc, 1, range(150, 350, 10), x=600) == []
    assert walk(lc, 2, range(150, 350, 10), x=100) == ["in"]


def test_first_appearance_on_far_side_not_counted(make_config):
    lc = LineCounter(make_config().counting)
    assert walk(lc, 1, range(300, 400, 10)) == []


def test_set_line_resets_sides(make_config):
    lc = LineCounter(make_config().counting)
    walk(lc, 1, [100, 150])
    lc.set_line([(0.5, 0.0), (0.5, 1.0)])  # vertical line
    assert lc.states == {}


def test_zone_enter_and_leave(make_config):
    cfg = make_config(counting__mode="zone", counting__zone_min_frames=2)
    zc = ZoneCounter(cfg.counting)
    # zone is the centre square (160..480 x 120..360); anchor = bottom centre
    ys = [60, 70, 80, 200, 210, 220, 230, 450, 460, 470]
    assert walk(zc, 1, ys, x=320, dt=0.5) == ["in", "out"]


def test_zone_single_frame_glitch_ignored(make_config):
    cfg = make_config(counting__mode="zone", counting__zone_min_frames=2)
    zc = ZoneCounter(cfg.counting)
    ys = [60, 70, 200, 70, 80]  # one frame inside only
    assert walk(zc, 1, ys, x=320, dt=0.5) == []
