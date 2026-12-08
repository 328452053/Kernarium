// SPDX-License-Identifier: Apache-2.0
// Compiled only into the controller relay shared with the Android image,
// whose sources are Apache-2.0.
#pragma once

#include <cstdio>

#define KERNARIUM_GAMEPAD_LOG(level, ...) \
    (std::fputs(level " " LOG_TAG ": ", stderr), \
     std::fprintf(stderr, __VA_ARGS__), std::fputc('\n', stderr))

#define ALOGE(...) KERNARIUM_GAMEPAD_LOG("error", __VA_ARGS__)
#define ALOGW(...) KERNARIUM_GAMEPAD_LOG("warning", __VA_ARGS__)
#define ALOGI(...) KERNARIUM_GAMEPAD_LOG("info", __VA_ARGS__)
