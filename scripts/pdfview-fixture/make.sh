#!/bin/sh
# Rebuilds main.pdf and main.synctex.gz from main.tex, and the same from slides.tex (Beamer) and from
# talk.tex, talk-split.tex and talk-pages.tex (a Beamer talk with notes, talkbody.tex, the second with them beside
# each slide, the third with them on pages of their own), and from media.tex (transitions, movies of clip.webm, links)
# and from title.tex (a title whose words the abstract has too)
# (scripts/check_web_pdfview.py uses them; CI has no TeX).
# The same bytes each time: fixed dates and ids, and the build folder in SyncTeX's paths made /work.
set -e
cd "$(dirname "$0")"
work=$(cd "$(mktemp -d)" && pwd -P)
cp talkbody.tex clip.webm "$work/"
for doc in main slides talk talk-split talk-pages media title; do
  cp $doc.tex "$work/"
  (cd "$work" && for _ in 1 2; do SOURCE_DATE_EPOCH=0 FORCE_SOURCE_DATE=1 pdflatex -synctex=1 -interaction=nonstopmode $doc.tex >/dev/null; done)
  cp "$work/$doc.pdf" .
  gunzip -c "$work/$doc.synctex.gz" | sed "s#^\(Input:[0-9]*:\)$work/#\1/work/#" | gzip -9n > $doc.synctex.gz
done
rm -rf "$work"
