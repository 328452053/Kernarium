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

/*
 * Checks the 24-bit RGB hardware buffer (AHARDWAREBUFFER_FORMAT_R8G8B8_UNORM, HAL_PIXEL_FORMAT_RGB_888).
 *
 * The host has no 24-bit pixel format, so the buffer allocator backs a buffer that only the GPU touches with the
 * four-byte format that has no alpha channel, and refuses every buffer that the CPU could index at three bytes a
 * pixel. An application that draws into such buffers (a 3DS emulator keeps its two screens in them) needs the first
 * half to work, and an application that locks one needs the second half to say no instead of corrupting memory.
 *
 * For each of the sizes 240x400, 241x400 and 240x320 (an odd width has a row padded to the pixel stride) a buffer
 * with the usage GPU_SAMPLED_IMAGE | GPU_FRAMEBUFFER is checked for:
 *
 *  - supported, allocated, and described with the format, the size, the layer count and the usage that were asked
 *    for, at the stride of the four-byte plane that backs the buffer: a row of four bytes a pixel, padded to
 *    16 bytes (240, 244 and 240 pixels for the sizes below);
 *  - an OpenGL ES texture over it whose internal format is GL_RGB8, by glEGLImageTargetTexture2DOES and by
 *    glEGLImageTargetTexStorageEXT where the driver offers it;
 *  - a complete framebuffer over the texture, and over a renderbuffer, and a clear whose alpha is below one that
 *    reads back with alpha 255, as the texture samples with alpha 255;
 *  - one storage behind the texture and the renderbuffer: what a clear through the renderbuffer leaves is read
 *    back, and sampled, through the texture before it is rewritten, and the texture's rewrite is read through the
 *    renderbuffer. Every sampling draw starts from a sentinel in its target and is followed by a glGetError;
 *  - glTexSubImage2D with GL_RGB over the texture, and glCopyImageSubDataOES to and from a GL_RGB8 texture, read
 *    back pixel for pixel;
 *  - a CPU lock refused.
 *
 * Beside them: a buffer that is also for the CPU is refused (neither supported nor allocated), a buffer for the CPU
 * alone is reported unsupported (and not allocated), and a buffer for the GPU and the display's overlay allocates.
 *
 * Every check prints one line, "PASS name" or "FAIL name: why", and a line that starts with two spaces is a note of
 * the case above it. The last line is "PASS: N checks, M failed" or "FAIL: N checks, M failed". The exit status is 0
 * when every check passed and 1 otherwise. A run with no OpenGL ES context fails the checks that need one.
 *
 * Usage: kernarium_ahb_rgb888
 */

#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#include <GLES3/gl31.h>
#include <GLES2/gl2ext.h>
#include <android/hardware_buffer.h>

namespace {

constexpr uint32_t kFormat = AHARDWAREBUFFER_FORMAT_R8G8B8_UNORM;
constexpr uint64_t kGpuUsage = AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_GPU_FRAMEBUFFER;
constexpr int kColorTolerance = 1;
constexpr uint32_t kProbeSize = 16;

struct Size {
    uint32_t width;
    uint32_t height;
};
constexpr Size kSizes[] = {{240, 400}, {241, 400}, {240, 320}};

struct Tally {
    int checks = 0;
    int failed = 0;
};
Tally gTally;

void note(const char* format, ...) __attribute__((format(printf, 1, 2)));
void note(const char* format, ...) {
    printf("  ");
    va_list arguments;
    va_start(arguments, format);
    vprintf(format, arguments);
    va_end(arguments);
    printf("\n");
}

// One check, one line. `why` is the reason of a failure and is not printed for a pass.
void verdict(bool ok, const char* name, const char* why) {
    gTally.checks++;
    if (ok) {
        printf("PASS %s\n", name);
        return;
    }
    gTally.failed++;
    printf("FAIL %s: %s\n", name, why[0] ? why : "failed");
}

struct Gl {
    EGLDisplay display = EGL_NO_DISPLAY;
    EGLSurface surface = EGL_NO_SURFACE;
    EGLContext context = EGL_NO_CONTEXT;
    GLuint program = 0;
    GLint textureLocation = -1;
    GLuint probeTexture = 0;
    GLuint probeFramebuffer = 0;
    PFNEGLGETNATIVECLIENTBUFFERANDROIDPROC getClientBuffer = nullptr;
    PFNEGLCREATEIMAGEKHRPROC createImage = nullptr;
    PFNEGLDESTROYIMAGEKHRPROC destroyImage = nullptr;
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC imageTarget = nullptr;
    PFNGLEGLIMAGETARGETTEXSTORAGEEXTPROC imageStorage = nullptr;
    PFNGLEGLIMAGETARGETRENDERBUFFERSTORAGEOESPROC imageRenderbuffer = nullptr;
    PFNGLCOPYIMAGESUBDATAOESPROC copyImage = nullptr;
};

void drainErrors() {
    while (glGetError() != GL_NO_ERROR) {
    }
}

// The vertex shader covers the viewport with one triangle; the fragment shader writes the texel at the middle of the
// texture it samples, so that what the sampler returns for the buffer (its alpha above all) is read back.
const char* kVertexShader =
        "#version 300 es\n"
        "void main() {\n"
        "    vec2 corner = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));\n"
        "    gl_Position = vec4(corner * 2.0 - 1.0, 0.0, 1.0);\n"
        "}\n";
const char* kFragmentShader =
        "#version 300 es\n"
        "precision highp float;\n"
        "uniform sampler2D source;\n"
        "out vec4 color;\n"
        "void main() {\n"
        "    color = texture(source, vec2(0.5, 0.5));\n"
        "}\n";

GLuint compile(GLenum type, const char* source) {
    GLuint shader = glCreateShader(type);
    glShaderSource(shader, 1, &source, nullptr);
    glCompileShader(shader);
    GLint status = 0;
    glGetShaderiv(shader, GL_COMPILE_STATUS, &status);
    if (!status) {
        char log[512] = {};
        glGetShaderInfoLog(shader, sizeof log - 1, nullptr, log);
        note("shader: %s", log);
        glDeleteShader(shader);
        return 0;
    }
    return shader;
}

void nearest(GLuint texture) {
    glBindTexture(GL_TEXTURE_2D, texture);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
}

bool createGl(Gl* g) {
    g->display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    EGLint major = 0, minor = 0;
    if (g->display == EGL_NO_DISPLAY || !eglInitialize(g->display, &major, &minor)) {
        note("eglInitialize failed (0x%x)", eglGetError());
        return false;
    }
    eglBindAPI(EGL_OPENGL_ES_API);
    const EGLint configAttributes[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
                                       EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
                                       EGL_NONE};
    EGLConfig config = nullptr;
    EGLint configs = 0;
    if (!eglChooseConfig(g->display, configAttributes, &config, 1, &configs) || configs == 0) {
        note("no OpenGL ES 3 pbuffer config (0x%x)", eglGetError());
        return false;
    }
    const EGLint surfaceAttributes[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE};
    g->surface = eglCreatePbufferSurface(g->display, config, surfaceAttributes);
    const EGLint contextAttributes[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
    g->context = eglCreateContext(g->display, config, EGL_NO_CONTEXT, contextAttributes);
    if (g->surface == EGL_NO_SURFACE || g->context == EGL_NO_CONTEXT ||
        !eglMakeCurrent(g->display, g->surface, g->surface, g->context)) {
        note("no current OpenGL ES 3 context (0x%x)", eglGetError());
        return false;
    }
    g->getClientBuffer = reinterpret_cast<PFNEGLGETNATIVECLIENTBUFFERANDROIDPROC>(
            eglGetProcAddress("eglGetNativeClientBufferANDROID"));
    g->createImage = reinterpret_cast<PFNEGLCREATEIMAGEKHRPROC>(eglGetProcAddress("eglCreateImageKHR"));
    g->destroyImage = reinterpret_cast<PFNEGLDESTROYIMAGEKHRPROC>(eglGetProcAddress("eglDestroyImageKHR"));
    g->imageTarget = reinterpret_cast<PFNGLEGLIMAGETARGETTEXTURE2DOESPROC>(
            eglGetProcAddress("glEGLImageTargetTexture2DOES"));
    g->imageStorage = reinterpret_cast<PFNGLEGLIMAGETARGETTEXSTORAGEEXTPROC>(
            eglGetProcAddress("glEGLImageTargetTexStorageEXT"));
    g->imageRenderbuffer = reinterpret_cast<PFNGLEGLIMAGETARGETRENDERBUFFERSTORAGEOESPROC>(
            eglGetProcAddress("glEGLImageTargetRenderbufferStorageOES"));
    g->copyImage = reinterpret_cast<PFNGLCOPYIMAGESUBDATAOESPROC>(eglGetProcAddress("glCopyImageSubDataOES"));
    if (!g->getClientBuffer || !g->createImage || !g->destroyImage || !g->imageTarget || !g->imageRenderbuffer ||
        !g->copyImage) {
        note("the driver lacks EGL images over hardware buffers, the renderbuffer target or the image copy");
        return false;
    }

    GLuint vertex = compile(GL_VERTEX_SHADER, kVertexShader);
    GLuint fragment = compile(GL_FRAGMENT_SHADER, kFragmentShader);
    if (!vertex || !fragment) return false;
    g->program = glCreateProgram();
    glAttachShader(g->program, vertex);
    glAttachShader(g->program, fragment);
    glLinkProgram(g->program);
    GLint linked = 0;
    glGetProgramiv(g->program, GL_LINK_STATUS, &linked);
    glDeleteShader(vertex);
    glDeleteShader(fragment);
    if (!linked) {
        note("the shader program did not link");
        return false;
    }
    g->textureLocation = glGetUniformLocation(g->program, "source");

    // The target of the sampling check: a plain RGBA texture, which keeps whatever alpha the sampler returned.
    glGenTextures(1, &g->probeTexture);
    glBindTexture(GL_TEXTURE_2D, g->probeTexture);
    glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA8, kProbeSize, kProbeSize);
    glGenFramebuffers(1, &g->probeFramebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, g->probeFramebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, g->probeTexture, 0);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE || glGetError() != GL_NO_ERROR) {
        note("the RGBA8 target of the sampling check is not a complete framebuffer");
        return false;
    }
    return true;
}

// What the byte `channel` of the pixel at (x, y) holds in the picture of `seed`.
uint8_t pixel(uint32_t seed, uint32_t x, uint32_t y, uint32_t channel) {
    return static_cast<uint8_t>(seed * 53 + x * 3 + y * 7 + channel * 61 + 11);
}

// A hardware buffer as an OpenGL ES texture and a framebuffer that renders into it.
struct Import {
    EGLImageKHR image = EGL_NO_IMAGE_KHR;
    GLuint texture = 0;
    GLuint framebuffer = 0;
    uint32_t width = 0;
    uint32_t height = 0;
};

void destroyImport(const Gl& g, Import* im) {
    if (im->framebuffer) glDeleteFramebuffers(1, &im->framebuffer);
    if (im->texture) glDeleteTextures(1, &im->texture);
    if (im->image != EGL_NO_IMAGE_KHR) g.destroyImage(g.display, im->image);
    *im = Import();
}

bool importBuffer(const Gl& g, AHardwareBuffer* buffer, uint32_t width, uint32_t height, Import* im, char* why,
                  size_t whySize) {
    im->width = width;
    im->height = height;
    drainErrors();
    const EGLint attributes[] = {EGL_IMAGE_PRESERVED_KHR, EGL_TRUE, EGL_NONE};
    im->image = g.createImage(g.display, EGL_NO_CONTEXT, EGL_NATIVE_BUFFER_ANDROID, g.getClientBuffer(buffer),
                              attributes);
    if (im->image == EGL_NO_IMAGE_KHR) {
        snprintf(why, whySize, "eglCreateImageKHR failed (0x%x)", eglGetError());
        return false;
    }
    glGenTextures(1, &im->texture);
    nearest(im->texture);
    g.imageTarget(GL_TEXTURE_2D, static_cast<GLeglImageOES>(im->image));
    const GLenum error = glGetError();
    if (error != GL_NO_ERROR) {
        snprintf(why, whySize, "glEGLImageTargetTexture2DOES -> GL error 0x%x", error);
        return false;
    }
    glGenFramebuffers(1, &im->framebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, im->framebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, im->texture, 0);
    return true;
}

// The row stride in pixels that the allocator reports for a buffer of `width`: the buffer is backed by a four-byte
// pixel, and the row of it is padded to 16 bytes. A stride of three bytes a pixel (241 for a width of 241) would put
// a row that a consumer indexes at the wrong place.
uint32_t expectedStride(uint32_t width) {
    const uint32_t rowBytes = (width * 4 + 15) / 16 * 16;
    return rowBytes / 4;
}

bool closeTo(int got, int want) {
    return got >= want - kColorTolerance && got <= want + kColorTolerance;
}

bool pixelIs(const uint8_t* got, int r, int g, int b, int a) {
    return closeTo(got[0], r) && closeTo(got[1], g) && closeTo(got[2], b) && got[3] == a;
}

// Reads the middle pixel of the bound framebuffer, which is `width` by `height`; the GL error, if any.
GLenum readMiddle(uint32_t width, uint32_t height, uint8_t* out) {
    glFinish();
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    drainErrors();
    glReadPixels(static_cast<GLint>(width / 2), static_cast<GLint>(height / 2), 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, out);
    return glGetError();
}

// Clears the bound framebuffer to a colour with alpha below one and reads the middle pixel.
GLenum clearAndRead(uint32_t width, uint32_t height, const GLfloat* color, uint8_t* out) {
    drainErrors();
    glViewport(0, 0, static_cast<GLsizei>(width), static_cast<GLsizei>(height));
    glDisable(GL_SCISSOR_TEST);
    glClearColor(color[0], color[1], color[2], color[3]);
    glClear(GL_COLOR_BUFFER_BIT);
    const GLenum cleared = glGetError();
    const GLenum read = readMiddle(width, height, out);
    return cleared != GL_NO_ERROR ? cleared : read;
}

// What the sampling target holds before each draw. No check expects it, and its alpha is not 255, so a draw that
// never happened, or that a GL error cut short, shows as this value and not as the colour of an earlier draw.
constexpr uint8_t kSentinel[4] = {1, 2, 3, 4};

// Clears the RGBA8 target to the sentinel, draws the middle texel of `texture` into it and reads it; the GL error of
// the draw and the read, if any.
GLenum sampleMiddle(const Gl& g, GLuint texture, uint8_t* out) {
    drainErrors();
    glBindFramebuffer(GL_FRAMEBUFFER, g.probeFramebuffer);
    glViewport(0, 0, kProbeSize, kProbeSize);
    glDisable(GL_BLEND);
    glDisable(GL_SCISSOR_TEST);
    glClearColor(kSentinel[0] / 255.0f, kSentinel[1] / 255.0f, kSentinel[2] / 255.0f, kSentinel[3] / 255.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    glUseProgram(g.program);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, texture);
    glUniform1i(g.textureLocation, 0);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    glFinish();
    const GLenum drawn = glGetError();
    drainErrors();
    const GLenum read = readMiddle(kProbeSize, kProbeSize, out);
    return drawn != GL_NO_ERROR ? drawn : read;
}

// Uploads the picture of `seed` as tightly packed GL_RGB rows into the bound texture.
bool uploadRgb(GLuint texture, uint32_t width, uint32_t height, uint32_t seed) {
    uint8_t* rows = static_cast<uint8_t*>(malloc(static_cast<size_t>(width) * height * 3));
    if (!rows) return false;
    for (uint32_t y = 0; y < height; y++) {
        for (uint32_t x = 0; x < width; x++) {
            for (uint32_t c = 0; c < 3; c++) rows[(static_cast<size_t>(y) * width + x) * 3 + c] = pixel(seed, x, y, c);
        }
    }
    drainErrors();
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    glBindTexture(GL_TEXTURE_2D, texture);
    glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, static_cast<GLsizei>(width), static_cast<GLsizei>(height), GL_RGB,
                    GL_UNSIGNED_BYTE, rows);
    free(rows);
    glFinish();
    return glGetError() == GL_NO_ERROR;
}

// Reads the framebuffer back and compares every pixel with the picture of `seed`; alpha has to be 255.
bool framebufferHolds(GLuint framebuffer, uint32_t width, uint32_t height, uint32_t seed, char* why, size_t whySize) {
    uint8_t* bytes = static_cast<uint8_t*>(malloc(static_cast<size_t>(width) * height * 4));
    if (!bytes) {
        snprintf(why, whySize, "no memory for the read-back");
        return false;
    }
    glBindFramebuffer(GL_FRAMEBUFFER, framebuffer);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    drainErrors();
    glReadPixels(0, 0, static_cast<GLsizei>(width), static_cast<GLsizei>(height), GL_RGBA, GL_UNSIGNED_BYTE, bytes);
    const GLenum error = glGetError();
    uint64_t wrong = 0;
    uint32_t firstX = 0, firstY = 0;
    uint8_t firstGot[4] = {}, firstWant[4] = {};
    for (uint32_t y = 0; y < height && error == GL_NO_ERROR; y++) {
        for (uint32_t x = 0; x < width; x++) {
            const uint8_t* got = bytes + (static_cast<size_t>(y) * width + x) * 4;
            const uint8_t want[4] = {pixel(seed, x, y, 0), pixel(seed, x, y, 1), pixel(seed, x, y, 2), 255};
            if (memcmp(got, want, 4) != 0) {
                if (!wrong) {
                    firstX = x;
                    firstY = y;
                    memcpy(firstGot, got, 4);
                    memcpy(firstWant, want, 4);
                }
                wrong++;
            }
        }
    }
    free(bytes);
    if (error != GL_NO_ERROR) {
        snprintf(why, whySize, "glReadPixels -> GL error 0x%x", error);
        return false;
    }
    if (wrong) {
        snprintf(why, whySize, "%llu pixels differ, first at (%u,%u): read (%u,%u,%u,%u), wanted (%u,%u,%u,%u)",
                 static_cast<unsigned long long>(wrong), firstX, firstY, firstGot[0], firstGot[1], firstGot[2],
                 firstGot[3], firstWant[0], firstWant[1], firstWant[2], firstWant[3]);
        return false;
    }
    return true;
}

GLuint makeRgb8Texture(uint32_t width, uint32_t height) {
    GLuint texture = 0;
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGB8, static_cast<GLsizei>(width), static_cast<GLsizei>(height));
    nearest(texture);
    return texture;
}

GLuint framebufferOver(GLuint texture) {
    GLuint framebuffer = 0;
    glGenFramebuffers(1, &framebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, framebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0);
    return framebuffer;
}

// The GL checks of one imported buffer, each named after its size.
void checkGl(const Gl& g, AHardwareBuffer* buffer, uint32_t width, uint32_t height) {
    char name[96], why[512];
    Import im;
    why[0] = 0;
    const bool imported = importBuffer(g, buffer, width, height, &im, why, sizeof why);
    snprintf(name, sizeof name, "texture-format-%ux%u", width, height);
    if (!imported) {
        verdict(false, name, why);
        static const char* const dependent[] = {"framebuffer-texture", "framebuffer-renderbuffer", "alpha-clear",
                                                "shared-storage",      "alpha-sampled",            "upload",
                                                "copy"};
        for (const char* d : dependent) {
            snprintf(name, sizeof name, "%s-%ux%u", d, width, height);
            verdict(false, name, "the buffer could not be imported");
        }
        destroyImport(g, &im);
        return;
    }

    // Internal format of the texture over the buffer, both ways of making it.
    {
        GLint fromTarget = 0, fromStorage = 0;
        glBindTexture(GL_TEXTURE_2D, im.texture);
        glGetTexLevelParameteriv(GL_TEXTURE_2D, 0, GL_TEXTURE_INTERNAL_FORMAT, &fromTarget);
        bool storageOk = true;
        if (g.imageStorage) {
            GLuint storageTexture = 0;
            glGenTextures(1, &storageTexture);
            nearest(storageTexture);
            drainErrors();
            g.imageStorage(GL_TEXTURE_2D, static_cast<GLeglImageOES>(im.image), nullptr);
            const GLenum error = glGetError();
            glGetTexLevelParameteriv(GL_TEXTURE_2D, 0, GL_TEXTURE_INTERNAL_FORMAT, &fromStorage);
            storageOk = error == GL_NO_ERROR && fromStorage == GL_RGB8;
            glDeleteTextures(1, &storageTexture);
        } else {
            note("glEGLImageTargetTexStorageEXT is not offered");
        }
        note("internal format 0x%x by glEGLImageTargetTexture2DOES, 0x%x by glEGLImageTargetTexStorageEXT", fromTarget,
             fromStorage);
        snprintf(why, sizeof why, "internal format 0x%x (target) and 0x%x (storage), wanted GL_RGB8 (0x%x)", fromTarget,
                 fromStorage, GL_RGB8);
        verdict(fromTarget == GL_RGB8 && storageOk, name, why);
    }

    // The texture as a framebuffer attachment.
    glBindFramebuffer(GL_FRAMEBUFFER, im.framebuffer);
    const GLenum textureStatus = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    const bool textureComplete = textureStatus == GL_FRAMEBUFFER_COMPLETE;
    snprintf(name, sizeof name, "framebuffer-texture-%ux%u", width, height);
    snprintf(why, sizeof why, "glCheckFramebufferStatus 0x%x, wanted GL_FRAMEBUFFER_COMPLETE", textureStatus);
    verdict(textureComplete, name, why);

    // The renderbuffer over the same image, as a framebuffer attachment.
    GLuint renderbuffer = 0, renderbufferFramebuffer = 0;
    glGenRenderbuffers(1, &renderbuffer);
    glBindRenderbuffer(GL_RENDERBUFFER, renderbuffer);
    drainErrors();
    g.imageRenderbuffer(GL_RENDERBUFFER, static_cast<GLeglImageOES>(im.image));
    const GLenum renderbufferError = glGetError();
    glGenFramebuffers(1, &renderbufferFramebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, renderbufferFramebuffer);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, renderbuffer);
    const GLenum renderbufferStatus = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    const bool renderbufferComplete = renderbufferError == GL_NO_ERROR && renderbufferStatus == GL_FRAMEBUFFER_COMPLETE;
    snprintf(name, sizeof name, "framebuffer-renderbuffer-%ux%u", width, height);
    snprintf(why, sizeof why, "glEGLImageTargetRenderbufferStorageOES -> GL error 0x%x, glCheckFramebufferStatus 0x%x",
             renderbufferError, renderbufferStatus);
    verdict(renderbufferComplete, name, why);

    // The format has no alpha channel: a clear with alpha below one reads back with alpha 255, through the texture
    // and, with another colour, through the renderbuffer.
    const GLfloat textureColor[4] = {64.0f / 255.0f, 128.0f / 255.0f, 192.0f / 255.0f, 64.0f / 255.0f};
    const GLfloat renderbufferColor[4] = {200.0f / 255.0f, 100.0f / 255.0f, 50.0f / 255.0f, 10.0f / 255.0f};
    uint8_t textureRead[4] = {}, renderbufferRead[4] = {};
    if (textureComplete) {
        glBindFramebuffer(GL_FRAMEBUFFER, im.framebuffer);
        clearAndRead(width, height, textureColor, textureRead);
    }
    if (renderbufferComplete) {
        glBindFramebuffer(GL_FRAMEBUFFER, renderbufferFramebuffer);
        clearAndRead(width, height, renderbufferColor, renderbufferRead);
    }
    snprintf(name, sizeof name, "alpha-clear-%ux%u", width, height);
    snprintf(why, sizeof why, "texture (%u,%u,%u,%u), renderbuffer (%u,%u,%u,%u), wanted (64,128,192,255) and "
             "(200,100,50,255)", textureRead[0], textureRead[1], textureRead[2], textureRead[3], renderbufferRead[0],
             renderbufferRead[1], renderbufferRead[2], renderbufferRead[3]);
    verdict(pixelIs(textureRead, 64, 128, 192, 255) && pixelIs(renderbufferRead, 200, 100, 50, 255), name, why);

    // One storage behind both views. The renderbuffer's clear, which nothing has rewritten, is what the texture holds:
    // read through the texture's framebuffer and sampled through the texture. Then the texture's framebuffer is
    // cleared again and the renderbuffer reads that. Views with storage of their own (each clear and each read passes
    // above) would show the texture's earlier clear and the renderbuffer's.
    snprintf(name, sizeof name, "shared-storage-%ux%u", width, height);
    if (textureComplete && renderbufferComplete) {
        uint8_t throughTexture[4] = {}, sampledRenderbuffer[4] = {}, throughRenderbuffer[4] = {};
        glBindFramebuffer(GL_FRAMEBUFFER, im.framebuffer);
        const GLenum readError = readMiddle(width, height, throughTexture);
        const GLenum sampleError = sampleMiddle(g, im.texture, sampledRenderbuffer);
        glBindFramebuffer(GL_FRAMEBUFFER, im.framebuffer);
        const GLenum clearError = clearAndRead(width, height, textureColor, textureRead);
        glBindFramebuffer(GL_FRAMEBUFFER, renderbufferFramebuffer);
        const GLenum renderbufferReadError = readMiddle(width, height, throughRenderbuffer);
        snprintf(why, sizeof why,
                 "the renderbuffer cleared (200,100,50,10): read through the texture (%u,%u,%u,%u), sampled (%u,%u,%u,%u); "
                 "then the texture cleared (64,128,192,64): read through the renderbuffer (%u,%u,%u,%u); GL errors 0x%x "
                 "0x%x 0x%x 0x%x; wanted (200,100,50,255) twice, then (64,128,192,255)",
                 throughTexture[0], throughTexture[1], throughTexture[2], throughTexture[3], sampledRenderbuffer[0],
                 sampledRenderbuffer[1], sampledRenderbuffer[2], sampledRenderbuffer[3], throughRenderbuffer[0],
                 throughRenderbuffer[1], throughRenderbuffer[2], throughRenderbuffer[3], readError, sampleError,
                 clearError, renderbufferReadError);
        verdict(readError == GL_NO_ERROR && sampleError == GL_NO_ERROR && clearError == GL_NO_ERROR &&
                        renderbufferReadError == GL_NO_ERROR && pixelIs(throughTexture, 200, 100, 50, 255) &&
                        pixelIs(sampledRenderbuffer, 200, 100, 50, 255) && pixelIs(throughRenderbuffer, 64, 128, 192, 255),
                name, why);
    } else {
        verdict(false, name, "the texture and the renderbuffer are not both complete framebuffers");
    }
    glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glDeleteFramebuffers(1, &renderbufferFramebuffer);
    glDeleteRenderbuffers(1, &renderbuffer);

    // The texture as the sampler reads it, after the texture's own clear: alpha 1, and no GL error.
    uint8_t sampled[4] = {};
    const GLenum samplerError = textureComplete ? sampleMiddle(g, im.texture, sampled) : GL_INVALID_OPERATION;
    snprintf(name, sizeof name, "alpha-sampled-%ux%u", width, height);
    snprintf(why, sizeof why, "sampled (%u,%u,%u,%u) with GL error 0x%x, wanted (64,128,192,255) and none", sampled[0],
             sampled[1], sampled[2], sampled[3], samplerError);
    verdict(samplerError == GL_NO_ERROR && pixelIs(sampled, 64, 128, 192, 255), name, why);

    // glTexSubImage2D with GL_RGB over the texture, read back pixel for pixel.
    snprintf(name, sizeof name, "upload-%ux%u", width, height);
    why[0] = 0;
    bool uploaded = uploadRgb(im.texture, width, height, 1);
    if (!uploaded) snprintf(why, sizeof why, "glTexSubImage2D with GL_RGB -> GL error");
    verdict(uploaded && framebufferHolds(im.framebuffer, width, height, 1, why, sizeof why), name, why);

    // glCopyImageSubDataOES from a GL_RGB8 texture into the buffer's texture and from it into another GL_RGB8 one.
    snprintf(name, sizeof name, "copy-%ux%u", width, height);
    why[0] = 0;
    bool copied = false;
    {
        GLuint plainIn = makeRgb8Texture(width, height);
        GLuint plainOut = makeRgb8Texture(width, height);
        GLuint plainOutFramebuffer = framebufferOver(plainOut);
        copied = uploadRgb(plainIn, width, height, 2);
        drainErrors();
        if (copied) {
            g.copyImage(plainIn, GL_TEXTURE_2D, 0, 0, 0, 0, im.texture, GL_TEXTURE_2D, 0, 0, 0, 0,
                        static_cast<GLsizei>(width), static_cast<GLsizei>(height), 1);
            const GLenum into = glGetError();
            copied = into == GL_NO_ERROR;
            if (!copied) snprintf(why, sizeof why, "the copy into the buffer's texture -> GL error 0x%x", into);
        } else {
            snprintf(why, sizeof why, "the upload of the source picture failed");
        }
        glFinish();
        copied = copied && framebufferHolds(im.framebuffer, width, height, 2, why, sizeof why);
        if (copied) {
            copied = uploadRgb(im.texture, width, height, 3);
            if (copied) {
                g.copyImage(im.texture, GL_TEXTURE_2D, 0, 0, 0, 0, plainOut, GL_TEXTURE_2D, 0, 0, 0, 0,
                            static_cast<GLsizei>(width), static_cast<GLsizei>(height), 1);
                const GLenum from = glGetError();
                copied = from == GL_NO_ERROR;
                if (!copied) snprintf(why, sizeof why, "the copy out of the buffer's texture -> GL error 0x%x", from);
            } else {
                snprintf(why, sizeof why, "the second upload failed");
            }
            glFinish();
            copied = copied && framebufferHolds(plainOutFramebuffer, width, height, 3, why, sizeof why);
        }
        glBindFramebuffer(GL_FRAMEBUFFER, 0);
        glDeleteFramebuffers(1, &plainOutFramebuffer);
        glDeleteTextures(1, &plainIn);
        glDeleteTextures(1, &plainOut);
    }
    verdict(copied, name, why);

    destroyImport(g, &im);
}

// The allocator's answer for a buffer of the format: isSupported and allocate.
struct Answer {
    int supported;
    int rc;
    AHardwareBuffer* buffer;
};

Answer ask(uint32_t width, uint32_t height, uint64_t usage) {
    AHardwareBuffer_Desc desc = {};
    desc.width = width;
    desc.height = height;
    desc.layers = 1;
    desc.format = kFormat;
    desc.usage = usage;
    Answer answer = {};
    answer.supported = AHardwareBuffer_isSupported(&desc);
    answer.rc = AHardwareBuffer_allocate(&desc, &answer.buffer);
    if (answer.rc != 0) answer.buffer = nullptr;
    return answer;
}

// Whether every usage of the list is refused: not supported, and not allocated.
bool allRefused(const uint64_t* usages, size_t count, char* why, size_t whySize) {
    bool ok = true;
    size_t used = 0;
    why[0] = 0;
    for (size_t i = 0; i < count; i++) {
        const Answer answer = ask(240, 400, usages[i]);
        note("usage 0x%llx: isSupported=%d allocate=%d", static_cast<unsigned long long>(usages[i]), answer.supported,
             answer.rc);
        if (answer.supported != 0 || answer.buffer) {
            ok = false;
            if (used < whySize) {
                used += snprintf(why + used, whySize - used, "%susage 0x%llx: supported %d, allocate %d",
                                 used ? "; " : "", static_cast<unsigned long long>(usages[i]), answer.supported,
                                 answer.rc);
            }
        }
        if (answer.buffer) AHardwareBuffer_release(answer.buffer);
    }
    return ok;
}

// The checks of one size. The ones that need a buffer or a context fail with the reason when there is none.
void checkBuffer(const Gl* g, uint32_t width, uint32_t height) {
    char name[96], why[320];
    AHardwareBuffer_Desc desc = {};
    desc.width = width;
    desc.height = height;
    desc.layers = 1;
    desc.format = kFormat;
    desc.usage = kGpuUsage;
    const int supported = AHardwareBuffer_isSupported(&desc);
    snprintf(name, sizeof name, "supported-%ux%u", width, height);
    snprintf(why, sizeof why, "AHardwareBuffer_isSupported -> %d", supported);
    verdict(supported == 1, name, why);

    AHardwareBuffer* buffer = nullptr;
    const int rc = AHardwareBuffer_allocate(&desc, &buffer);
    snprintf(name, sizeof name, "allocated-%ux%u", width, height);
    snprintf(why, sizeof why, "AHardwareBuffer_allocate -> %d (0x%08x)", rc, static_cast<unsigned>(rc));
    verdict(rc == 0 && buffer, name, why);
    if (rc != 0 || !buffer) {
        static const char* const dependent[] = {"described",     "texture-format",
                                                "framebuffer-texture",   "framebuffer-renderbuffer",
                                                "alpha-clear",   "shared-storage",
                                                "alpha-sampled", "upload",
                                                "copy",          "lock-refused"};
        for (const char* check : dependent) {
            snprintf(name, sizeof name, "%s-%ux%u", check, width, height);
            verdict(false, name, "no buffer");
        }
        return;
    }

    AHardwareBuffer_Desc described = {};
    AHardwareBuffer_describe(buffer, &described);
    note("described %ux%u layers %u format %u usage 0x%llx stride %u", described.width, described.height,
         described.layers, described.format, static_cast<unsigned long long>(described.usage), described.stride);
    snprintf(name, sizeof name, "described-%ux%u", width, height);
    snprintf(why, sizeof why,
             "described %ux%u layers %u format %u usage 0x%llx stride %u, wanted %ux%u layers 1 format %u usage 0x%llx "
             "and a stride of %u (a four-byte row padded to 16 bytes)",
             described.width, described.height, described.layers, described.format,
             static_cast<unsigned long long>(described.usage), described.stride, width, height, kFormat,
             static_cast<unsigned long long>(kGpuUsage), expectedStride(width));
    verdict(described.width == width && described.height == height && described.layers == 1 &&
                    described.format == kFormat && described.usage == kGpuUsage &&
                    described.stride == expectedStride(width),
            name, why);

    if (g) {
        checkGl(*g, buffer, width, height);
    } else {
        static const char* const needGl[] = {"texture-format", "framebuffer-texture", "framebuffer-renderbuffer",
                                             "alpha-clear",    "shared-storage",      "alpha-sampled",
                                             "upload",         "copy"};
        for (const char* check : needGl) {
            snprintf(name, sizeof name, "%s-%ux%u", check, width, height);
            verdict(false, name, "no OpenGL ES context");
        }
    }

    // A buffer that was not asked for with CPU usage is not lockable: the lock is refused for reading and for
    // writing, and gives no address.
    const uint64_t lockUsages[] = {AHARDWAREBUFFER_USAGE_CPU_READ_RARELY, AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY};
    bool refused = true;
    char locks[128] = {};
    size_t used = 0;
    for (uint64_t usage : lockUsages) {
        void* mapped = nullptr;
        const int lockRc = AHardwareBuffer_lock(buffer, usage, -1, nullptr, &mapped);
        if (lockRc == 0) AHardwareBuffer_unlock(buffer, nullptr);
        if (lockRc == 0 || mapped) refused = false;
        used += snprintf(locks + used, sizeof locks - used, "%slock 0x%llx -> %d", used ? ", " : "",
                         static_cast<unsigned long long>(usage), lockRc);
    }
    note("%s", locks);
    snprintf(name, sizeof name, "lock-refused-%ux%u", width, height);
    snprintf(why, sizeof why, "a CPU lock of a GPU-only buffer succeeded (%s)", locks);
    verdict(refused, name, why);
    AHardwareBuffer_release(buffer);
}

}  // namespace

int main() {
    Gl gl;
    const bool haveGl = createGl(&gl);
    if (!haveGl) note("no usable OpenGL ES context: the checks over the texture, the framebuffer and the copies fail");

    for (const Size& size : kSizes) checkBuffer(haveGl ? &gl : nullptr, size.width, size.height);

    char why[320];
    // A buffer for the GPU and the CPU alike is refused: its callers index a locked row at three bytes a pixel.
    const uint64_t withCpu[] = {
            kGpuUsage | AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN | AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN,
            AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_CPU_READ_RARELY,
            AHARDWAREBUFFER_USAGE_GPU_FRAMEBUFFER | AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY,
            AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_COMPOSER_OVERLAY |
                    AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN,
    };
    verdict(allRefused(withCpu, sizeof withCpu / sizeof withCpu[0], why, sizeof why), "gpu-cpu-refused", why);

    // A buffer for the CPU alone is reported unsupported, which the CTS and applications take as a missing format.
    const uint64_t cpuOnly[] = {
            AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN | AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN,
            AHARDWAREBUFFER_USAGE_CPU_READ_RARELY,
            AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY,
    };
    verdict(allRefused(cpuOnly, sizeof cpuOnly / sizeof cpuOnly[0], why, sizeof why), "cpu-only-unsupported", why);

    // The display's overlay is a GPU usage: the buffer allocates, as a scanout that the host cannot show is dropped.
    {
        const Answer answer = ask(240, 400, AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE |
                                                    AHARDWAREBUFFER_USAGE_COMPOSER_OVERLAY);
        note("overlay: isSupported=%d allocate=%d", answer.supported, answer.rc);
        snprintf(why, sizeof why, "isSupported %d, allocate %d (0x%08x)", answer.supported, answer.rc,
                 static_cast<unsigned>(answer.rc));
        verdict(answer.supported == 1 && answer.buffer, "overlay-allocates", why);
        if (answer.buffer) AHardwareBuffer_release(answer.buffer);
    }

    printf("%s: %d checks, %d failed\n", gTally.failed ? "FAIL" : "PASS", gTally.checks, gTally.failed);
    return gTally.failed ? 1 : 0;
}
