#!/bin/bash
set -euxo pipefail
mkdir -p "$PREFIX/bin"
$CC $CFLAGS $CPPFLAGS hello.c -o "$PREFIX/bin/qa-hello" $LDFLAGS -lz
