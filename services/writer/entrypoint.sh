#!/bin/sh
set -eu
umask 077
# Attach to the independently managed browser over loopback CDP.
# Restart this service only while idle; never supervise the browser here.
exec node src/server.js
