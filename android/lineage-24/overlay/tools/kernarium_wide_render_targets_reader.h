// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdint.h>

#include "kernarium_wide_render_targets_window.h"

/*
 * A window that an AImageReader owns, for the rows that read a rendered window
 * back on the CPU. A producer renders into the window as it does into the
 * layer of showTestWindow; readReaderWindow then reads the newest image's
 * pixels through AImage_getPlaneData, which locks the buffer with the fence
 * the producer queued it with.
 */
struct ReaderPixels {
    int format = 0;
    int width = 0;
    int height = 0;
    /* How many images the reader's listener acquired. */
    int images = 0;
    /* What AImage_getPlaneData returned: 0 is AMEDIA_OK, anything else a refusal. */
    int planeStatus = 0;
    const uint8_t* data = nullptr;
    int length = 0;
    int rowStride = 0;
    int pixelStride = 0;
    /* The descriptors the process held just before and just after that call. */
    int descriptorsBefore = 0;
    int descriptorsAfter = 0;
};

/* Opens a reader of the pixel format and its window. Returns nullptr, or why not. */
const char* openReaderWindow(int format, int width, int height, TestWindow* opened);

/*
 * Waits up to the given milliseconds for an image, then reads the newest one. The
 * pixels stay valid until closeReaderWindow. Returns nullptr, or why not; a
 * refusal of AImage_getPlaneData is not an error here but planeStatus.
 */
const char* readReaderWindow(int waitMilliseconds, ReaderPixels* pixels);

/* Closes the reader and releases its images. */
void closeReaderWindow();
