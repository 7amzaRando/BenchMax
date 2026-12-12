"""Dataset size reporting on the Connection tab (bytes -> human string)."""

from backend.ops.datasets import _path_size, format_dataset_size


class TestFormatDatasetSize:
    def test_zero_or_missing(self):
        assert format_dataset_size(0) == "—"
        assert format_dataset_size(-5) == "—"

    def test_below_one_mb_is_rounded(self):
        assert format_dataset_size(500 * 1024) == "~1 MB"

    def test_megabytes(self):
        assert format_dataset_size(int(5.5 * 1024 * 1024)) == "5.5 MB"
        assert format_dataset_size(200 * 1024 * 1024) == "200 MB"

    def test_gigabytes(self):
        assert format_dataset_size(2 * 1024 ** 3) == "2.00 GB"


class TestPathSize:
    def test_file(self, tmp_path):
        p = tmp_path / "a.json"
        p.write_bytes(b"x" * 1234)
        assert _path_size(p) == 1234

    def test_directory_sums_files(self, tmp_path):
        d = tmp_path / "d"
        (d / "nested").mkdir(parents=True)
        (d / "a").write_bytes(b"x" * 100)
        (d / "nested" / "b").write_bytes(b"y" * 50)
        assert _path_size(d) == 150

    def test_missing(self, tmp_path):
        assert _path_size(tmp_path / "nope") == 0
