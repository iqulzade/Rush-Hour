"""The third-party files are exactly the ones checked when they were added (docs/vendor.md
names their sources and licenses). .gitattributes keeps git from changing their line ends."""

import hashlib
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1]
PINNED = {   # SHA-256 of the files as published
    "static/vendor/echarts-6.1.0.min.js": "b66b25aeb4df84e33199dc21694014d336d222cbd9deb0e5a7c14bd6aa0d0fd0",
    "static/vendor/echarts-LICENSE.txt": "634293835b43a6dd2094fa39182a3d9a6b9ca43b7fdb9ac354e8037af2a3093a",
    "static/vendor/echarts-NOTICE.txt": "d491d358344f842685c1b1585970999db65fe30ecf7ef3867af8814f4016c016",
    "static/fonts/caladea-400-latin.woff2": "367a4c4dd45c762f6f680ccedbbf18be9d10e13b068aad2813ece1dba881369b",
    "static/fonts/caladea-400-latin-ext.woff2": "cbc25eef5aa32ced1a47c7f2b537c52b99dacbd1f78a6fe5a124a898fee9b38d",
    "static/fonts/caladea-700-latin.woff2": "6a6549b8ec8be5ad7db66f28dee13ea008710379e7bd992870eb2d7ac14c9c3a",
    "static/fonts/caladea-700-latin-ext.woff2": "30eaca73350d1096e2c9004614e9b5c05374815d1df55db931d2ed7e4d276a28",
    "static/fonts/caladea-OFL.txt": "ccdab61d371d8c8683a128a92cd7d498dbdb1d37689f7cb21f1bf6b16658d213",
    "static/fonts/courier-prime-400-latin.woff2": "f09844e1f4fe9e67df2cc77474519e68756d559b4648278b9dd4f03c8ac9c31f",
    "static/fonts/courier-prime-400-latin-ext.woff2": "efbea074e3d87eecd5bcc05fc363853b68e703a45ecb896cd804c80c9918acd0",
    "static/fonts/courier-prime-700-latin.woff2": "5c7ae1cc9aae183453565c836b74a1b988f5f2e52b65098decb909b3930957ec",
    "static/fonts/courier-prime-700-latin-ext.woff2": "b7ce6854b9082533919ab47566fc92e9dac95d9a9cc209f5ee1922faa6a19ea9",
    "static/fonts/courier-prime-OFL.txt": "9a755af092b494944c99f471be6fddd19b006a448fefdc4717e4ee0aa09a97b0",
    "app/vendor/qrcodegen.py": "b089855caf16185c61421ea4927c1b213cf9468940d71fa8ab11ef83662dcc84",
}


@pytest.mark.parametrize("path, sha", sorted(PINNED.items()))
def test_a_vendored_file_is_the_checked_one(path, sha):
    assert hashlib.sha256((WEB / path).read_bytes()).hexdigest() == sha


def test_every_vendored_file_is_pinned():
    found = {p.relative_to(WEB).as_posix() for folder in ("static/vendor", "static/fonts", "app/vendor")
             for p in (WEB / folder).iterdir() if p.is_file()}
    assert found == set(PINNED)
