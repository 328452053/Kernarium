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
#include <stdint.h>
#include <unistd.h>

#include <media/NdkImage.h>
#include <media/NdkImageReader.h>

#include "kernarium_wide_render_targets_reader.h"

namespace {

constexpr int kImages = 4;
constexpr int kDescriptorLimit = 4096;
constexpr int kListenerSettleMilliseconds = 100;

AImageReader* gReader = nullptr;
/*
 * The newest image the listener acquired. The listener's thread stores into it
 * and the reading thread takes from it, each with one atomic exchange, so that
 * whichever has an image owns it alone.
 */
AImage* gNewest = nullptr;
/* The image whose pixels the caller was given. */
AImage* gHeld = nullptr;
int gAcquired = 0;
/* How many listener calls are running: the listener's thread releases images and so opens and closes descriptors. */
int gInside = 0;

struct Inside {
    Inside() { __atomic_fetch_add(&gInside, 1, __ATOMIC_ACQ_REL); }
    ~Inside() { __atomic_fetch_sub(&gInside, 1, __ATOMIC_ACQ_REL); }
};

void onImageAvailable(void* /*context*/, AImageReader* reader) {
    Inside inside;
    AImage* image = nullptr;
    if (AImageReader_acquireLatestImage(reader, &image) != AMEDIA_OK || image == nullptr) {
        return;
    }
    __atomic_fetch_add(&gAcquired, 1, __ATOMIC_RELAXED);
    AImage* older = __atomic_exchange_n(&gNewest, image, __ATOMIC_ACQ_REL);
    if (older != nullptr) {
        AImage_delete(older);
    }
}

/* Registered at the end, in place of onImageAvailable, so that no image is stored once the reader closes. */
void ignoreImage(void* /*context*/, AImageReader* /*reader*/) {}

AImageReader_ImageListener gListener = {nullptr, onImageAvailable};
AImageReader_ImageListener gQuiet = {nullptr, ignoreImage};

int countDescriptors() {
    int open = 0;
    for (int descriptor = 0; descriptor < kDescriptorLimit; ++descriptor) {
        if (fcntl(descriptor, F_GETFD) != -1) {
            ++open;
        }
    }
    return open;
}

}  // namespace

const char* openReaderWindow(int format, int width, int height, TestWindow* opened) {
    if (gReader != nullptr) {
        return "a reader window is already open";
    }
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
    while (__atomic_load_n(&gNewest, __ATOMIC_ACQUIRE) == nullptr) {
        if (waited >= waitMilliseconds) {
            return "no image reached the reader";
        }
        usleep(10 * 1000);
        waited += 10;
    }
    /*
     * The frames are all queued. Stop the listener and wait out a call that began before that, so
     * that the descriptor counts around the lock are not moved by its thread.
     */
    AImageReader_setImageListener(gReader, &gQuiet);
    usleep(kListenerSettleMilliseconds * 1000);
    for (int idle = 0; __atomic_load_n(&gInside, __ATOMIC_ACQUIRE) != 0 && idle < 200; ++idle) {
        usleep(10 * 1000);
    }
    if (gHeld != nullptr) {
        AImage_delete(gHeld);
    }
    gHeld = __atomic_exchange_n(&gNewest, nullptr, __ATOMIC_ACQ_REL);
    if (gHeld == nullptr) {
        return "no image reached the reader";
    }
    pixels->images = __atomic_load_n(&gAcquired, __ATOMIC_RELAXED);
    AImage_getFormat(gHeld, &pixels->format);
    AImage_getWidth(gHeld, &pixels->width);
    AImage_getHeight(gHeld, &pixels->height);
    uint8_t* data = nullptr;
    pixels->descriptorsBefore = countDescriptors();
    pixels->planeStatus = AImage_getPlaneData(gHeld, 0, &data, &pixels->length);
    pixels->descriptorsAfter = countDescriptors();
    if (pixels->planeStatus == AMEDIA_OK) {
        pixels->data = data;
        AImage_getPlaneRowStride(gHeld, 0, &pixels->rowStride);
        AImage_getPlanePixelStride(gHeld, 0, &pixels->pixelStride);
    }
    return nullptr;
}

void closeReaderWindow() {
    if (gReader == nullptr) {
        return;
    }
    AImageReader_setImageListener(gReader, &gQuiet);
    if (gHeld != nullptr) {
        AImage_delete(gHeld);
        gHeld = nullptr;
    }
    AImage* newest = __atomic_exchange_n(&gNewest, nullptr, __ATOMIC_ACQ_REL);
    if (newest != nullptr) {
        AImage_delete(newest);
    }
    AImageReader_delete(gReader);
    gReader = nullptr;
    newest = __atomic_exchange_n(&gNewest, nullptr, __ATOMIC_ACQ_REL);
    if (newest != nullptr) {
        AImage_delete(newest);
    }
    gAcquired = 0;
}
