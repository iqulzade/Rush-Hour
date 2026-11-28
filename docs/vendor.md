# Third-party files

Files the app serves or runs that we did not write. Each was downloaded from its official
source on 28 Nov 2026, checked, and is pinned by its SHA-256 in
`web-server/tests/test_vendor.py`. `.gitattributes` keeps git from changing their line ends,
so the deployed copies are byte for byte the published ones.

| File(s) | What | Version | License | Source and check |
|---|---|---|---|---|
| `web-server/static/vendor/echarts-6.1.0.min.js` (+ `echarts-LICENSE.txt`, `echarts-NOTICE.txt`) | Apache ECharts, the charts | 6.1.0 (19 May 2026) | Apache-2.0 | npm registry tarball `echarts-6.1.0.tgz`; its SHA-512 matched npm's published integrity |
| `web-server/static/fonts/caladea-*.woff2` (+ `caladea-OFL.txt`) | Caladea, the text face (Cambria's measurements) | Google Fonts build | SIL OFL 1.1 | Google Fonts (`fonts.googleapis.com/css2`, latin and latin-ext subsets); license from `github.com/google/fonts/ofl/caladea` |
| `web-server/static/fonts/courier-prime-*.woff2` (+ `courier-prime-OFL.txt`) | Courier Prime, the numbers' face | Google Fonts build | SIL OFL 1.1 | as above, `ofl/courierprime` |
| `web-server/app/vendor/qrcodegen.py` | Nayuki's QR Code generator, the join QR on the admin page (the license is in the file's header) | 1.8.0 | MIT | the GitHub tag `v1.8.0` (`python/qrcodegen.py`), byte for byte the file in PyPI's `qrcodegen-1.8.0-py3-none-any.whl`; it imports only the standard library |

Caladea's original release is under Apache-2.0; Google Fonts distributes it under the OFL
(its `METADATA.pb` says `license: "OFL"`), and that is the build we serve.

To update a file: download it the same way into an empty folder, check it as above, replace
it here and in `test_vendor.py`, and note the change in the commit.
