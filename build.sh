#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
compiler=${ZANC:-zanc2}
python=${PYTHON:-python3}
out=${OUT_DIR:-build/release}
flags=(--publish -Oz --strip)
suffix=
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) suffix=.exe;; esac
if [[ ${1:-desktop} == test || ${1:-desktop} == test-tabs || ${1:-desktop} == test-accounts ]]; then
    out=build/test
    flags=(-O0)
    if [[ -n "$suffix" ]]; then flags+=(--icon icons/ZanDesk.ico); fi
fi
mkdir -p "$out"
compile() {
    "$compiler" --auto-stdlib "${flags[@]}" "$@"
}
window_assets=(
    --embed VERSION=desk-version.txt --embed client/DeskWindow.html=desk-window.html
    --embed client/assistance.svg=assistance.svg --embed icons/ZanDesk.png=desk-logo.png
)
client() {
    local deps=()
    local verbose=()
    if [[ -n ${ZANDESK_DEPS_FILE:-} ]]; then deps=(--emit-deps "$ZANDESK_DEPS_FILE"); fi
    if [[ -n ${ZANDESK_VERBOSE:-} ]]; then verbose=(--verbose); fi
    compile ${deps[@]+"${deps[@]}"} ${verbose[@]+"${verbose[@]}"} client/AssistTools.zan client/DeskSession.zan client/DeskTabs.zan client/FileTransfer.zan client/Device*.zan client/Desktop.zan client/DeskFileClipboard.zan client/Frames*.zan client/Pairing.zan client/PeerLink.zan \
        helper/MouseOutput.zan "${window_assets[@]}" --embed config/app.json=client-defaults.json "$@"
}
server() {
    (cd accounts && go build -trimpath -ldflags="-s -w" -o "../$out/ZanDeskServer$suffix" .)
}
test_phase() {
    printf 'ZANDESK_TEST_PHASE=%s\n' "$1"
}
case "${1:-desktop}" in
    server|accounts) server ;;
    test-accounts)
        test_phase build-server
        server
        test_phase go-tests
        (cd accounts && go test ./...)
        test_phase build-devices
        compile client/Pairing.zan client/DeviceStore.zan client/DeviceRequest.zan tests/DeviceTest.zan -o "$out/DeviceTest$suffix"
        test_phase devices
        "$python" -E tests/devices.py "$out/DeviceTest$suffix" "$out/ZanDeskServer$suffix" ;;
    desktop)
        if [[ -n "$suffix" ]]; then client --subsystem windows --icon icons/ZanDesk.ico -o "$out/ZanDesk.exe"
        elif [[ $(uname -s) == Linux ]]; then client --no-pkg-gen --link-mode shared -o "$out/ZanDesk"
        else client -o "$out/ZanDesk"
        fi ;;
    linux-objects)
        "$compiler" --target linux-x64 --precompile-runtime "$out/rtlinux"
        client --no-pkg-gen --target linux-x64 -c -o "$out/gui.o" ;;
    android|android-x64)
        arch=arm64
        name=ZanDesk
        if [[ $1 == android-x64 ]]; then arch=x64; name=ZanDesk-x64; fi
        shell="build/apk-shell-$arch"
        "$python" -I tools/android_shell.py "$compiler" "$shell"
        export ZAN_APK_SHELL="$shell"
        client client/DeskAndroidInput.zan --target "android-$arch" --apk-package dev.zan.zandesk --apk-label ZanDesk \
            --emit-apk "$out/$name.apk" -o "$out/$name.so" ;;
    ios)
        client --target ios-arm64 --ipa-bundle-id dev.zan.zandesk --ipa-name ZanDesk \
            --icon icons/ZanDesk.png --emit-ipa build/ZanDesk-raw.ipa -o build/ZanDeskIos
        "$python" -I tools/package_apple.py ios build/ZanDesk-raw.ipa "$out/ZanDesk.ipa" ;;
    macos-arm64|macos-x64)
        client --target "$1" -o "build/ZanDesk-$1-bin"
        "$python" -I tools/package_apple.py "$1" "build/ZanDesk-$1-bin" "$out/ZanDesk-$1.zip" ;;
    benchmark)
        "$compiler" --auto-stdlib -Oz --strip client/Frames*.zan tests/CodecBenchmark.zan -o "$out/CodecBenchmark$suffix"
        "$out/CodecBenchmark$suffix" ;;
    test|test-tabs)
        if [[ $1 == test-tabs && -z "$suffix" ]]; then
            printf 'test-tabs requires Windows\n' >&2
            exit 2
        fi
        test_phase build-server
        server
        if [[ $1 == test ]]; then
            test_phase go-tests
            (cd accounts && go test ./...)
        fi
        if [[ -n "$suffix" ]]; then
            if [[ $1 == test ]]; then
                test_phase build-input
                compile -D ZANDESK_INPUT_TEST helper/MouseOutput.zan tests/InputTest.zan -o "$out/InputTest$suffix"
                test_phase input
                "$out/InputTest$suffix"
            fi
            test_phase build-tabs
            compile -D ZANDESK_LAN_TEST -D ZANDESK_TAB_TEST client/Pairing.zan client/PeerLink.zan client/AssistTools.zan client/DeskSession.zan client/DeskTabs.zan client/FileTransfer.zan client/Device*.zan client/Desktop.zan client/DeskFileClipboard.zan tests/SessionAdapters.zan tests/TabWindowTest.zan \
                "${window_assets[@]}" -o "$out/TabWindowTest$suffix"
            if [[ $1 == test-tabs ]]; then
                test_phase tabs
                "$python" -I tests/run.py --tabs-only
                exit 0
            fi
        fi
        test_phase build-link
        compile client/Pairing.zan client/PeerLink.zan client/AssistTools.zan tests/LinkTest.zan -o "$out/LinkTest$suffix"
        test_phase build-session
        compile -D ZANDESK_LAN_TEST client/Pairing.zan client/PeerLink.zan client/AssistTools.zan client/DeskSession.zan client/DeskTabs.zan client/FileTransfer.zan tests/SessionAdapters.zan tests/SessionTest.zan -o "$out/SessionTest$suffix"
        test_phase build-frames
        compile client/Frames*.zan tests/FramesTest.zan -o "$out/FramesTest$suffix"
        test_phase frames
        "$out/FramesTest$suffix"
        test_phase sessions
        "$python" -I tests/run.py
        test_phase relay
        "$python" -I tests/fallback.py "$out/ZanDeskServer$suffix" "$out/SessionTest$suffix"
        test_phase startup
        "$python" -I tests/server_start.py "$out/ZanDeskServer$suffix" ;;
    *) printf 'Usage: bash build.sh [desktop|linux-objects|server|test-accounts|android|android-x64|ios|macos-arm64|macos-x64|benchmark|test|test-tabs]\n' >&2; exit 2 ;;
esac
