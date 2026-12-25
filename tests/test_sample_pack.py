from PIL import Image

from demo.sample_pack import build


def test_upload_samples(tmp_path):
    build(tmp_path)
    expected = {"01_contract.png", "02_receipt.png", "03_notice.png", "04_log.png"}
    for sector in ("gym", "pt", "academy"):
        folder = tmp_path / sector
        files = sorted(folder.glob("*.png"))
        assert {p.name for p in files} == expected | ({"05_reply.png"} if sector == "gym" else set())
        for path in files:
            assert path.stat().st_size < 10 * 1024 * 1024
            with Image.open(path) as image:
                assert image.format == "PNG"
                assert image.width * image.height <= 40_000_000
                assert image.convert("L").getextrema()[0] < 64
            with Image.open(path) as image:
                image.verify()
