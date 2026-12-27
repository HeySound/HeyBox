#!/bin/sh
# Generate both fnOS app and launcher icons with ImageMagick 7.
set -eu
cd "$(dirname "$0")/../fnos"
mkdir -p app/ui/images
for size in 64 256; do
    case "$size" in 64) icon=ICON.PNG ;; 256) icon=ICON_256.PNG ;; esac
    magick -size 1024x1024 'gradient:#37BEFF-#2155E5' \
        \( +clone -fill black -colorize 100 -fill white -draw 'roundrectangle 32,32 991,991 220,220' \) \
        -alpha off -compose CopyOpacity -composite -compose Over \
        -fill white -stroke none -draw '
            roundrectangle 177,449 254,574 39,39
            roundrectangle 295,339 372,684 39,39
            roundrectangle 413,222 490,801 39,39
            roundrectangle 531,352 608,671 39,39
            roundrectangle 649,285 726,738 39,39
            roundrectangle 767,421 844,602 39,39' \
        -resize "${size}x${size}" -colorspace sRGB -depth 8 -strip -define png:exclude-chunk=date,time "PNG32:$icon"
    cp "$icon" "app/ui/images/icon_${size}.png"
done
