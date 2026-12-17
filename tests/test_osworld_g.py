"""Tests for OSWorld-G (point parsing + bbox/polygon containment)."""
import asyncio
import base64
import struct
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import backend.benchmarks.osworld_g as osworld_g

from tests.conftest import GEN_SHAPES, make_gen

MINI_PATH = Path(__file__).resolve().parents[1] / "data" / "osworld_g_mini.json"
FULL_PATH = Path(__file__).resolve().parents[1] / "data" / "osworld_g_full.json"


def _png_bytes(width=200, height=100):
    """Minimal PNG with a valid IHDR header (no CRC/chunks needed for size)."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13) + b"IHDR"
        + struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        + b"\x00\x00\x00\x00"
    )


@pytest.fixture(autouse=True)
def _image_root(tmp_path, monkeypatch):
    """Serve a 200x100 screenshot from a temp data folder for every test."""
    (tmp_path / "shot.png").write_bytes(_png_bytes())
    monkeypatch.setattr(osworld_g, "dataset_load_dirs", lambda: [tmp_path])
    return tmp_path


def _sample(**overrides):
    """Default sample: 200x100 image, bbox [20, 10, 60, 40] → [20, 10, 80, 50]."""
    sample = {
        "task_id": "osworld-g/test-0",
        "id": "test-0",
        "instruction": "Open the settings menu.",
        "image_path": "shot.png",
        "image_size": [200, 100],
        "gui_types": ["Button", "Icon"],
        "box_type": "bbox",
        "box_coordinates": [20, 10, 60, 40],
        "mimo_bbox": [20, 10, 80, 50],
    }
    sample.update(overrides)
    return sample


def _bench(answer, shape="plain", thinking=None):
    from backend.benchmarks.osworld_g import OSWorldGBenchmark
    client = MagicMock()
    client.generate_completion = AsyncMock(
        return_value=make_gen(answer, shape=shape, thinking=thinking))
    return OSWorldGBenchmark(MagicMock(), client, quick_test=True), client


def _eval(answer, *, sample=None, shape="plain", thinking=None):
    bench, _client = _bench(answer, shape=shape, thinking=thinking)
    return asyncio.run(bench.evaluate_sample(
        {**_sample(), **(sample or {})}, {"temperature": 0.0}, "test-model"))


class TestParsePoint:
    @pytest.mark.parametrize("text,expected", [
        ("(120, 80)", (120, 80, False, "bracketed")),
        ("[120, 80]", (120, 80, False, "bracketed")),
        ("{120, 80}", (120, 80, False, "bracketed")),
        ("120, 80", (120, 80, False, "bare")),
        ("120 80", (120, 80, False, "bare")),
        ("<point>120 80</point>", (120, 80, False, "point_tag")),
        ("<point>(120, 80)</point>", (120, 80, False, "point_tag")),
        ("x=120, y=80", (120, 80, False, "labelled")),
        ("The target is at (120, 80). Done.", (120, 80, False, "bracketed")),
        ("(120.5, 80.25)", (120.5, 80.25, False, "bracketed")),
    ])
    def test_accepted_forms(self, text, expected):
        assert osworld_g._parse_point(text, (200, 100)) == expected

    def test_last_point_wins(self):
        text = "Ignore (10, 10) and (20, 20) - the real answer is (120, 80)."
        assert osworld_g._parse_point(text, (200, 100))[:2] == (120, 80)

    def test_tag_beats_bare_pair_inside_it(self):
        assert osworld_g._parse_point("<point>120 80</point>", (200, 100))[3] == "point_tag"

    def test_no_point_returns_none(self):
        assert osworld_g._parse_point("I cannot locate the element.", (200, 100)) is None
        assert osworld_g._parse_point("", (200, 100)) is None

    def test_normalized_values_are_scaled(self):
        assert osworld_g._parse_point("(0.5, 0.25)", (200, 100)) == (100.0, 25.0, True, "bracketed")

    def test_normalized_edge_is_scaled_to_full_size(self):
        assert osworld_g._parse_point("(1.0, 1.0)", (200, 100)) == (200.0, 100.0, True, "bracketed")

    def test_pixel_values_are_kept(self):
        assert osworld_g._parse_point("(150, 80)", (200, 100)) == (150, 80, False, "bracketed")

    def test_one_value_above_one_means_pixels(self):
        # "both values <= 1.0" is required for normalized; 0.5 here is a pixel.
        assert osworld_g._parse_point("(0.5, 80)", (200, 100)) == (0.5, 80, False, "bracketed")

    def test_normalized_without_image_size_raises(self):
        with pytest.raises(ValueError, match="image size is unknown"):
            osworld_g._parse_point("(0.5, 0.5)")

    def test_out_of_bounds_pixel_raises(self):
        with pytest.raises(ValueError, match="outside the image bounds"):
            osworld_g._parse_point("(500, 80)", (200, 100))

    def test_bounds_tolerance(self):
        # Exactly on the far edge and just past it (rounding) are accepted...
        assert osworld_g._parse_point("(200, 100)", (200, 100))[:2] == (200, 100)
        assert osworld_g._parse_point("(201.5, 99)", (200, 100))[:2] == (201.5, 99)
        # ...but clearly outside is rejected.
        with pytest.raises(ValueError, match="outside the image bounds"):
            osworld_g._parse_point("(203, 99)", (200, 100))

    def test_negative_normalized_point_raises(self):
        with pytest.raises(ValueError, match="outside the image bounds"):
            osworld_g._parse_point("(-0.1, 0.5)", (200, 100))


class TestRegionFromSample:
    def test_bbox_xywh_becomes_xyxy(self):
        box_type, region = osworld_g._region_from_sample(
            {"box_type": "bbox", "box_coordinates": [10, 20, 30, 40]})
        assert box_type == "bbox"
        assert region == (10, 20, 40, 60)

    def test_polygon_four_numbers_is_a_rectangle(self):
        box_type, region = osworld_g._region_from_sample(
            {"box_type": "polygon", "box_coordinates": [10, 20, 40, 60]})
        assert box_type == "polygon"
        assert region == [(10, 20), (40, 20), (40, 60), (10, 60)]

    def test_polygon_vertices(self):
        box_type, region = osworld_g._region_from_sample(
            {"box_type": "polygon", "box_coordinates": [20, 10, 80, 10, 50, 60]})
        assert box_type == "polygon"
        assert region == [(20, 10), (80, 10), (50, 60)]

    def test_missing_box_type_infers(self):
        assert osworld_g._region_from_sample({"box_coordinates": [1, 2, 3, 4]})[0] == "bbox"
        assert osworld_g._region_from_sample(
            {"box_coordinates": [0, 0, 5, 0, 2, 5]})[0] == "polygon"

    @pytest.mark.parametrize("sample", [
        {"box_type": "bbox", "box_coordinates": [1, 2, 3]},
        {"box_type": "polygon", "box_coordinates": [1, 2, 3, 4, 5]},
        {"box_type": "polygon", "box_coordinates": [1, 2]},
        {"box_type": "circle", "box_coordinates": [1, 2, 3, 4]},
        {"box_type": "bbox", "box_coordinates": ["a", "b", "c", "d"]},
        {"box_type": "bbox"},
    ])
    def test_malformed_raises(self, sample):
        with pytest.raises(ValueError):
            osworld_g._region_from_sample(sample)


class TestContainment:
    def test_bbox_inside(self):
        assert osworld_g._point_in_region(50, 30, "bbox", (20, 10, 80, 50))

    @pytest.mark.parametrize("point", [(20, 10), (80, 50), (20, 50), (80, 10), (50, 10)])
    def test_bbox_edges_count_as_inside(self, point):
        assert osworld_g._point_in_region(*point, "bbox", (20, 10, 80, 50))

    @pytest.mark.parametrize("point", [(19.9, 30), (80.1, 30), (50, 50.1), (50, 9.9)])
    def test_bbox_outside(self, point):
        assert not osworld_g._point_in_region(*point, "bbox", (20, 10, 80, 50))

    def test_bbox_reversed_coordinates_still_contain(self):
        assert osworld_g._point_in_region(50, 30, "bbox", (80, 50, 20, 10))

    TRIANGLE = [(20, 10), (80, 10), (50, 60)]

    def test_polygon_inside(self):
        assert osworld_g._point_in_polygon(50, 30, self.TRIANGLE)

    def test_polygon_outside(self):
        assert not osworld_g._point_in_polygon(10, 30, self.TRIANGLE)
        assert not osworld_g._point_in_polygon(50, 70, self.TRIANGLE)

    @pytest.mark.parametrize("point", [(50, 10), (35, 35), (65, 35)])
    def test_polygon_boundary_counts_as_inside(self, point):
        assert osworld_g._point_in_polygon(*point, self.TRIANGLE)

    def test_polygon_region_dispatch(self):
        region = [(10, 20), (40, 20), (40, 60), (10, 60)]
        assert osworld_g._point_in_region(25, 40, "polygon", region)
        assert not osworld_g._point_in_region(5, 40, "polygon", region)


class TestEvaluateSample:
    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_pixel_point_inside_bbox(self, shape):
        result = _eval("(50, 30)", shape=shape)
        assert result["correct"] is True
        assert result["extracted_code"] == "(50, 30)"
        assert result["scoring_details"]["parsed_point"] == [50.0, 30.0]
        assert result["scoring_details"]["normalized"] is False

    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_normalized_point_inside_bbox(self, shape):
        result = _eval("(0.25, 0.3)", shape=shape)  # → (50, 30) on 200x100
        assert result["correct"] is True
        assert result["scoring_details"]["parsed_point"] == [50.0, 30.0]
        assert result["scoring_details"]["normalized"] is True

    def test_bbox_edge_point_is_correct(self):
        assert _eval("(80, 50)")["correct"] is True
        assert _eval("(20, 10)")["correct"] is True

    def test_point_outside_bbox_is_incorrect(self):
        result = _eval("(150, 80)")
        assert result["correct"] is False
        assert "outside the expected bbox region" in result["error_message"]

    def test_polygon_sample_inside(self):
        sample = {"box_type": "polygon",
                  "box_coordinates": [20, 10, 80, 10, 50, 60]}
        result = _eval("(50, 30)", sample=sample)
        assert result["correct"] is True
        assert result["scoring_details"]["box_type"] == "polygon"
        assert result["scoring_details"]["expected_polygon"] == [
            [20.0, 10.0], [80.0, 10.0], [50.0, 60.0]]

    def test_polygon_sample_outside(self):
        sample = {"box_type": "polygon",
                  "box_coordinates": [20, 10, 80, 10, 50, 60]}
        assert _eval("(10, 30)", sample=sample)["correct"] is False

    def test_four_number_polygon_is_a_rectangle(self):
        sample = {"box_type": "polygon", "box_coordinates": [20, 10, 80, 50]}
        assert _eval("(50, 30)", sample=sample)["correct"] is True
        assert _eval("(90, 30)", sample=sample)["correct"] is False

    def test_think_block_point_is_not_scored(self):
        """Reasoning mentions another point; only the final answer may count."""
        result = _eval("(50, 30)", shape="think",
                       thinking="The icon at (180, 90) looks relevant...")
        assert result["correct"] is True
        assert result["scoring_details"]["parsed_point"] == [50.0, 30.0]

    def test_think_block_wrong_point_does_not_help(self):
        result = _eval("(150, 80)", shape="think",
                       thinking="Actually the element is at (50, 30).")
        assert result["correct"] is False

    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_empty_answer(self, shape):
        result = _eval("", shape=shape)
        assert result["correct"] is False
        assert result["scoring_details"]["no_answer"] is True
        assert result["error_message"]

    def test_unparseable_answer(self):
        result = _eval("I cannot locate the element.")
        assert result["correct"] is False
        assert "No point found" in result["error_message"]
        assert result["scoring_details"]["parsed_point"] is None

    def test_out_of_bounds_answer(self):
        result = _eval("(500, 300)")
        assert result["correct"] is False
        assert "outside the image bounds" in result["error_message"]

    def test_malformed_ground_truth_is_reported(self):
        result = _eval("(50, 30)", sample={"box_coordinates": [1, 2, 3]})
        assert result["correct"] is False
        assert "Malformed ground truth" in result["error_message"]

    def test_mimo_bbox_is_recorded_but_not_graded(self):
        # mimo_bbox far from the point; the official box contains it → correct.
        result = _eval("(50, 30)", sample={"mimo_bbox": [0, 0, 5, 5]})
        assert result["correct"] is True
        assert result["scoring_details"]["mimo_bbox"] == [0, 0, 5, 5]
        # Point inside mimo_bbox but outside the official box → incorrect.
        result = _eval("(3, 3)", sample={"mimo_bbox": [0, 0, 10, 10]})
        assert result["correct"] is False

    def test_scoring_details_shape(self):
        details = _eval("(0.25, 0.3)")["scoring_details"]
        assert details["gui_types"] == ["Button", "Icon"]
        assert details["category"] == "Button"
        assert details["box_type"] == "bbox"
        assert details["image_size"] == [200, 100]
        assert details["parsed_point"] == [50.0, 30.0]
        assert details["normalized"] is True
        assert details["expected_box"] == [20.0, 10.0, 80.0, 50.0]

    def test_image_is_sent_as_base64(self):
        bench, client = _bench("(50, 30)")
        asyncio.run(bench.evaluate_sample(_sample(), {}, "test-model"))
        kwargs = client.generate_completion.call_args.kwargs
        assert kwargs["images"] == [base64.b64encode(_png_bytes()).decode("utf-8")]

    def test_missing_image_runs_text_only(self, monkeypatch):
        monkeypatch.setattr(osworld_g, "dataset_load_dirs", lambda: [])
        bench, client = _bench("(50, 30)")
        result = asyncio.run(bench.evaluate_sample(_sample(), {}, "test-model"))
        assert result["scoring_details"]["images_missing"] is True
        assert "images" not in client.generate_completion.call_args.kwargs
        # Size still comes from the sample metadata.
        assert result["scoring_details"]["image_size"] == [200, 100]

    def test_png_header_is_the_size_fallback(self, _image_root):
        (_image_root / "header.png").write_bytes(_png_bytes(320, 240))
        sample = _sample(image_path="header.png", image_size=None)
        result = _eval("(50, 30)", sample=sample)
        assert result["scoring_details"]["image_size"] == [320, 240]
        assert result["correct"] is True

    def test_prompt_contains_instruction_not_ground_truth(self):
        prompt = _eval("(50, 30)")["prompt"]
        assert "Open the settings menu." in prompt
        assert "(x, y)" in prompt
        assert "box_coordinates" not in prompt
        assert "20, 10" not in prompt
        assert "mimo" not in prompt.lower()


class TestDataset:
    @pytest.mark.skipif(not MINI_PATH.exists(), reason="data/osworld_g_mini.json not generated yet")
    def test_mini_loads_through_benchmark(self):
        from backend.benchmarks.osworld_g import OSWorldGBenchmark
        data = OSWorldGBenchmark(MagicMock(), MagicMock(), quick_test=True).load_dataset()
        assert len(data) == 5
        assert all(item.get("task_id") for item in data)
        assert len({item["task_id"] for item in data}) == 5

    @pytest.mark.skipif(not FULL_PATH.exists(), reason="full OSWorld-G dataset not installed")
    def test_full_dataset_samples_are_well_formed(self):
        from backend.benchmarks.osworld_g import OSWorldGBenchmark
        data = OSWorldGBenchmark(MagicMock(), MagicMock()).load_dataset()
        assert len(data) == 510
        for item in data:
            assert item["task_id"]
            assert item["instruction"]
            assert item["image_path"]
            assert item["box_type"] in ("bbox", "polygon")
            osworld_g._region_from_sample(item)  # annotation parses

    def test_task_ids_generated_when_missing(self, monkeypatch):
        from backend.benchmarks.osworld_g import OSWorldGBenchmark
        bench = OSWorldGBenchmark(MagicMock(), MagicMock(), quick_test=True)
        monkeypatch.setattr(bench, "_resolve_dataset", lambda *args, **kwargs: "fake.json")
        monkeypatch.setattr(
            bench, "_load_json_cached",
            lambda path: [{"instruction": "a"}, {"task_id": "kept", "instruction": "b"}])
        data = bench.load_dataset()
        assert [item["task_id"] for item in data] == ["osworld_g/1", "kept"]

    def test_fetch_hint_when_dataset_missing(self, monkeypatch):
        from backend.benchmarks.osworld_g import OSWorldGBenchmark
        import backend.benchmarks.base as base_mod
        monkeypatch.setattr(base_mod, "resolve_data_file", lambda *args, **kwargs: None)
        bench = OSWorldGBenchmark(MagicMock(), MagicMock(), quick_test=True)
        with pytest.raises(FileNotFoundError, match="fetch_osworld_g.py"):
            bench.load_dataset()
