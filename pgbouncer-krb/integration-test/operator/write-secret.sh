#!/bin/sh
# Write the files in $1 to /etc/pgbouncer the way kubelet updates a secret volume:
# a new timestamped directory, the ..data symlink swapped to it with rename(2), then
# the old directory removed. The top-level files are symlinks through ..data, so they
# never change themselves, which is what the signaler's entr has to cope with.
set -eu
cd /etc/pgbouncer
# Docker fills a new named volume with the image's /etc/pgbouncer; a secret volume starts empty.
[ -L ..data ] || find . -mindepth 1 -delete
new="..$(date +%Y_%m_%d_%H_%M_%S.%N)"
mkdir "$new"
cp "$1"/* "$new"/
chmod 644 "$new"/*
old=$(readlink ..data || true)
ln -s "$new" ..data_tmp
mv -T ..data_tmp ..data
for file in "$new"/*; do
  name=$(basename "$file")
  [ -L "$name" ] || ln -s "..data/$name" "$name"
done
[ -z "$old" ] || rm -rf "$old"
