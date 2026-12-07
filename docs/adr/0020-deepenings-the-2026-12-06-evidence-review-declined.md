# Deepenings the 2026-12-06 evidence review declined

Accepted 2026-12-06, in the architecture review of the screenshot and evidence code and the grilling that followed it (#74, its slices #75–#78).

The review proposed deeper modules for the evidence code. The grilling accepted every recommendation, and narrowed one candidate (#78) to what it could carry. The parts it declined are written down, each with its reason, so that a later review does not suggest them again.

## Declined

- **A drawing-adapter interface for Pillow and the browser.** The browser draws an image's boxes in the page before the screenshot (`_mark`, in the same run-code). Pillow draws the boxes and the label on the file after it (`annotate`). The two share no point in the capture where one interface could stand: each would be the only adapter on its side, a hypothetical seam. Instead, whether Pillow draws is decided once and carried on the `Shot` (#78).
- **A blank-page check without Pillow.** Telling whether an image is one colour with the standard library means decoding and unfiltering the whole PNG in pure Python, about 2.7 million bytes at 1280×720, on every image. The lookup has already found the boxed element on the page, so a blank render is unlikely. Without Pillow the check is off, and `docs/GUIDE.md`'s Technical reference says so.

## Consequences

- Pillow stays optional (ADR 0011). Without it, an image is checked for its size and its boxes but not for a blank render, and its label is not drawn.
