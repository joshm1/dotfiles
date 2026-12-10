#!/bin/sh
# Reopens Alfred with "<keyword> <query>" so the aliased keyword handles the query.
exec /usr/bin/osascript \
  -e 'on run argv' \
  -e 'tell application id "com.runningwithcrayons.Alfred" to search (item 1 of argv) & " " & (item 2 of argv)' \
  -e 'end run' \
  "$1" "$2"
