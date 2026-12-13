"""Standard Taobao isolated-pad perfboard presets."""

from __future__ import annotations

from perfpilot.models.board import BoardSizeMM, BoardSpec, EdgeMarginMM

BOARD_PRESETS: dict[str, BoardSpec] = {
    "perf_2x8cm": BoardSpec(
        preset_id="perf_2x8cm",
        board_type="isolated_pad",
        cols=6,
        rows=28,
        pitch_mm=2.54,
        board_size_mm=BoardSizeMM(width_mm=20.0, height_mm=80.0),
        edge_margin_mm=EdgeMarginMM(top=5.71, bottom=5.71, left=3.65, right=3.65),
    ),
    "perf_5x7cm": BoardSpec(
        preset_id="perf_5x7cm",
        board_type="isolated_pad",
        cols=18,
        rows=24,
        pitch_mm=2.54,
        board_size_mm=BoardSizeMM(width_mm=50.0, height_mm=70.0),
        edge_margin_mm=EdgeMarginMM(top=5.79, bottom=5.79, left=3.41, right=3.41),
    ),
    "perf_7x9cm": BoardSpec(
        preset_id="perf_7x9cm",
        board_type="isolated_pad",
        cols=24,
        rows=30,
        pitch_mm=2.54,
        board_size_mm=BoardSizeMM(width_mm=70.0, height_mm=90.0),
        edge_margin_mm=EdgeMarginMM(top=8.17, bottom=8.17, left=5.79, right=5.79),
    ),
    "perf_9x15cm": BoardSpec(
        preset_id="perf_9x15cm",
        board_type="isolated_pad",
        cols=32,
        rows=54,
        pitch_mm=2.54,
        board_size_mm=BoardSizeMM(width_mm=90.0, height_mm=150.0),
        edge_margin_mm=EdgeMarginMM(top=7.69, bottom=7.69, left=5.63, right=5.63),
    ),
}


def get_board_preset(preset_id: str) -> BoardSpec:
    """Return a deep copy of a standard BoardSpec preset."""
    if preset_id not in BOARD_PRESETS:
        raise KeyError(f"Unknown board preset {preset_id!r}; available: {sorted(BOARD_PRESETS)}")
    return BOARD_PRESETS[preset_id].model_copy(deep=True)
