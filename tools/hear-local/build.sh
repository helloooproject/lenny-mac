#!/bin/sh
# builds the free on-Mac ears (Apple SpeechAnalyzer). Needs macOS 26+.
cd "$(dirname "$0")" && swiftc -O main.swift -o hear-local
