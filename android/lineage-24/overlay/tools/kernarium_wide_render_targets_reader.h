// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdint.h>

#include "kernarium_wide_render_targets_window.h"

/*
 * A window that an AImageReader owns, for the rows that read a rendered window
 * back on the CPU. A producer renders into the window as it does into the
 * layer of showTestWindow; readReaderWindow then reads an image's pixels
 * through AImage_getPlaneData, which locks the buffer with the fence its
 * producer queued it with.
 *
 * The lock only matters with a fence: without one nothing is handed over and
 * nothing can be closed twice. The reader's listener therefore keeps only
 * images that carried an acquire fence, a descriptor that is a sync file, and
 * the row reads one of those; if none of the frames carried one, the row
 * fails and says so.
 */
struct ReaderPixels {
    int format = 0;
    int width = 0;
    int height = 0;
    /* How many images the reader's listener acquired, and how many of them carried a fence. */
    int images = 0;
    int fencedImages = 0;
    /* Whether the fence of the image that was read had signalled when it was acquired. */
    bool fenceSignalled = false;
    /* The hardware buffer of the image that was read, as AHardwareBuffer_describe gives it. */
    bool described = false;
    uint32_t bufferFormat = 0;
    uint32_t bufferWidth = 0;
    uint32_t bufferHeight = 0;
    /* In pixels. */
    uint32_t bufferStride = 0;
    /* What AImage_getPlaneData returned: 0 is AMEDIA_OK, anything else a refusal. */
    int planeStatus = 0;
    const uint8_t* data = nullptr;
    int length = 0;
    /* What the NDK reported for plane 0, and the status of each query. */
    int rowStride = 0;
    int pixelStride = 0;
    int rowStrideStatus = 0;
    int pixelStrideStatus = 0;
    /* The descriptors the process held just before and just after the plane call. */
    int descriptorsBefore = 0;
    int descriptorsAfter = 0;
};

/* Opens a reader of the pixel format and its window. Returns nullptr, or why not. */
const char* openReaderWindow(int format, int width, int height, TestWindow* opened);

/*
 * Waits up to the given milliseconds for an image that carried an acquire fence,
 * silences the listener, and reads that image. The pixels stay valid until
 * closeReaderWindow. Returns nullptr, or why not; a refusal of AImage_getPlaneData
 * is not an error here but planeStatus.
 */
const char* readReaderWindow(int waitMilliseconds, ReaderPixels* pixels);

/* Silences the listener, then releases the images and closes the reader. */
void closeReaderWindow();
