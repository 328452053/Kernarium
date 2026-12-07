// SPDX-License-Identifier: Apache-2.0
/*
 * Copyright 2026 The Android Open Source Project
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

/* The AImageReader window of kernarium_wide_render_targets. */

#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

#include <android/hardware_buffer.h>
#include <media/NdkImage.h>
#include <media/NdkImageReader.h>

#include "kernarium_wide_render_targets_reader.h"

namespace {

constexpr int kImages = 4;
constexpr int kDescriptorLimit = 4096;
/* How long to wait for the listener to go quiet, in tens of milliseconds. */
constexpr int kQuietTries = 300;

AImageReader* gReader = nullptr;
/*
 * The newest image that carried an acquire fence. The listener's thread stores
 * into it and the reading thread takes from it, each with one atomic exchange,
 * so that whichever has an image owns it alone.
 */
AImage* gFenced = nullptr;
/* Whether that image's fence had signalled when it was acquired. */
int gFencedSignalled = 0;
/* The image whose pixels the caller was given. */
AImage* gHeld = nullptr;
int gHeldSignalled = 0;
int gAcquired = 0;
int gWithFence = 0;
/* Set before the listener's last wait; a call that sees it returns at once, touching nothing. */
int gStop = 0;
/* How many listener calls are running: the listener's thread releases images and so opens and closes descriptors. */
int gInside = 0;

/* A call counts itself in before it reads gStop, and the stopper sets gStop before it reads the count. */
struct Inside {
    Inside() { __atomic_fetch_add(&gInside, 1, __ATOMIC_SEQ_CST); }
    ~Inside() { __atomic_fetch_sub(&gInside, 1, __ATOMIC_SEQ_CST); }
};

/* 0 pending, 1 signalled, -1 not a descriptor that can be a fence. */
int fenceState(int descriptor) {
    if (descriptor < 0) {
        return -1;
    }
    struct pollfd state = {descriptor, POLLIN, 0};
    const int ready = poll(&state, 1, 0);
    if (ready < 0 || (state.revents & POLLNVAL) != 0) {
        return -1;
    }
    return ready > 0 ? 1 : 0;
}

void onImageAvailable(void* /*context*/, AImageReader* reader) {
    Inside inside;
    if (__atomic_load_n(&gStop, __ATOMIC_SEQ_CST) != 0) {
        return;
    }
    AImage* image = nullptr;
    int fence = -1;
    if (AImageReader_acquireLatestImageAsync(reader, &image, &fence) != AMEDIA_OK ||
        image == nullptr) {
        if (fence >= 0) {
            close(fence);
        }
        return;
    }
    __atomic_fetch_add(&gAcquired, 1, __ATOMIC_RELAXED);
    const int state = fenceState(fence);
    if (fence >= 0) {
        close(fence);
    }
    if (state < 0) {
        /* A frame without a fence leaves the lock nothing to hand over: wait for another. */
        AImage_delete(image);
        return;
    }
    __atomic_fetch_add(&gWithFence, 1, __ATOMIC_RELAXED);
    __atomic_store_n(&gFencedSignalled, state, __ATOMIC_RELAXED);
    AImage* older = __atomic_exchange_n(&gFenced, image, __ATOMIC_ACQ_REL);
    if (older != nullptr) {
        AImage_delete(older);
    }
}

AImageReader_ImageListener gListener = {nullptr, onImageAvailable};

int countDescriptors() {
    int open = 0;
    for (int descriptor = 0; descriptor < kDescriptorLimit; ++descriptor) {
        if (fcntl(descriptor, F_GETFD) != -1) {
            ++open;
        }
    }
    return open;
}

/*
 * Stops the listener and waits until no call of it is running, so that nothing but the caller
 * acquires, releases or opens a descriptor from here on. A callback the reader queued earlier
 * still runs, and returns at once. False if a call did not finish in time.
 */
bool silenceListener() {
    __atomic_store_n(&gStop, 1, __ATOMIC_SEQ_CST);
    for (int tries = 0; tries < kQuietTries; ++tries) {
        if (__atomic_load_n(&gInside, __ATOMIC_SEQ_CST) == 0) {
            return true;
        }
        usleep(10 * 1000);
    }
    return __atomic_load_n(&gInside, __ATOMIC_SEQ_CST) == 0;
}

}  // namespace

const char* openReaderWindow(int format, int width, int height, TestWindow* opened) {
    if (gReader != nullptr) {
        return "a reader window is already open";
    }
    __atomic_store_n(&gStop, 0, __ATOMIC_SEQ_CST);
    gAcquired = 0;
    gWithFence = 0;
    if (AImageReader_new(width, height, format, kImages, &gReader) != AMEDIA_OK ||
        gReader == nullptr) {
        gReader = nullptr;
        return "AImageReader_new failed";
    }
    ANativeWindow* window = nullptr;
    if (AImageReader_setImageListener(gReader, &gListener) != AMEDIA_OK) {
        closeReaderWindow();
        return "AImageReader_setImageListener failed";
    }
    if (AImageReader_getWindow(gReader, &window) != AMEDIA_OK || window == nullptr) {
        closeReaderWindow();
        return "AImageReader_getWindow failed";
    }
    opened->window = window;
    opened->width = width;
    opened->height = height;
    return nullptr;
}

const char* readReaderWindow(int waitMilliseconds, ReaderPixels* pixels) {
    if (gReader == nullptr) {
        return "no reader window is open";
    }
    int waited = 0;
    while (__atomic_load_n(&gFenced, __ATOMIC_ACQUIRE) == nullptr) {
        if (waited >= waitMilliseconds) {
            pixels->images = __atomic_load_n(&gAcquired, __ATOMIC_RELAXED);
            return pixels->images == 0
                           ? "no image reached the reader"
                           : "no frame carried an acquire fence, so the lock was not tried with one";
        }
        usleep(10 * 1000);
        waited += 10;
    }
    if (!silenceListener()) {
        return "the reader's listener did not finish a call, so the descriptors cannot be counted";
    }
    if (gHeld != nullptr) {
        AImage_delete(gHeld);
        gHeld = nullptr;
    }
    gHeld = __atomic_exchange_n(&gFenced, nullptr, __ATOMIC_ACQ_REL);
    if (gHeld == nullptr) {
        return "no image reached the reader";
    }
    gHeldSignalled = __atomic_load_n(&gFencedSignalled, __ATOMIC_RELAXED);
    pixels->images = __atomic_load_n(&gAcquired, __ATOMIC_RELAXED);
    pixels->fencedImages = __atomic_load_n(&gWithFence, __ATOMIC_RELAXED);
    pixels->fenceSignalled = gHeldSignalled != 0;
    AImage_getFormat(gHeld, &pixels->format);
    AImage_getWidth(gHeld, &pixels->width);
    AImage_getHeight(gHeld, &pixels->height);
    AHardwareBuffer* buffer = nullptr;
    if (AImage_getHardwareBuffer(gHeld, &buffer) == AMEDIA_OK && buffer != nullptr) {
        AHardwareBuffer_Desc description = {};
        AHardwareBuffer_describe(buffer, &description);
        pixels->described = true;
        pixels->bufferFormat = description.format;
        pixels->bufferWidth = description.width;
        pixels->bufferHeight = description.height;
        pixels->bufferStride = description.stride;
    }
    uint8_t* data = nullptr;
    pixels->descriptorsBefore = countDescriptors();
    pixels->planeStatus = AImage_getPlaneData(gHeld, 0, &data, &pixels->length);
    pixels->descriptorsAfter = countDescriptors();
    if (pixels->planeStatus == AMEDIA_OK) {
        pixels->data = data;
        pixels->rowStrideStatus = AImage_getPlaneRowStride(gHeld, 0, &pixels->rowStride);
        pixels->pixelStrideStatus = AImage_getPlanePixelStride(gHeld, 0, &pixels->pixelStride);
    }
    return nullptr;
}

/* The images go before the reader that they belong to: deleting one takes the reader's lock. */
void closeReaderWindow() {
    if (gReader == nullptr) {
        return;
    }
    if (!silenceListener()) {
        fprintf(stderr, "the reader's listener did not finish a call before the reader closed\n");
    }
    if (gHeld != nullptr) {
        AImage_delete(gHeld);
        gHeld = nullptr;
    }
    AImage* fenced = __atomic_exchange_n(&gFenced, nullptr, __ATOMIC_ACQ_REL);
    if (fenced != nullptr) {
        AImage_delete(fenced);
    }
    AImageReader_delete(gReader);
    gReader = nullptr;
}
