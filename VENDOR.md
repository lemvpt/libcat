# Third-party components

| Component | Where | Version | Licence |
|---|---|---|---|
| foliate-js (EPUB/MOBI/AZW3/FB2 rendering) | `app/static/vendor/foliate-js/` | commit `78914aef4466eb960965702401634c2cb348e9b1` (2026-05-01), copied without tests, rollup config, `ui/`, `reader.*` or `vendor/pdfjs` | MIT — see `LICENSE` in that folder |
| Barlow typeface (Jeremy Tribby) | `app/static/fonts/` | Google Fonts, latin + latin-ext subsets, weights 200/300/400/400i/600/700 | SIL Open Font License 1.1 |

To update foliate-js, check out a newer commit from https://github.com/johnfactotum/foliate-js, copy the same files over, and test an EPUB, a MOBI and an AZW3 in the reader.

Python dependencies are pinned in `requirements.txt`. The system tools in the image are poppler-utils (PDF covers, page counts and text) and libarchive-tools (`bsdtar`, which reads CBR/RAR5 and CBZ).
