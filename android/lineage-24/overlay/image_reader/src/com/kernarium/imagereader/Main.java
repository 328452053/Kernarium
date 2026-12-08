/*
 * SPDX-License-Identifier: Apache-2.0
 *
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

package com.kernarium.imagereader;

import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ImageFormat;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.hardware.HardwareBuffer;
import android.media.Image;
import android.media.ImageReader;
import android.media.ImageWriter;
import android.util.Half;
import android.view.Surface;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/**
 * Reads images on the CPU through ImageReader and Image.getPlanes(): RGBA half-float, and as controls 8-bit RGBA,
 * 10-bit RGBA and YUV 4:2:0. A row line gives each plane's pixel stride, row stride and length as the image reports
 * them, and the pixels are read through those numbers. The RGB images are drawn with a software canvas and the YUV
 * image is written through an ImageWriter, so no row depends on the GPU.
 *
 * Usage: kernarium_image_reader [--without-wide], which leaves out the half-float and 10-bit rows.
 */
public final class Main {
    private static final int WIDTH = 720;
    private static final int HEIGHT = 400;
    private static final long WAIT_MILLIS = 5000;
    private static final int[][] PATCHES = {
        {0, 128, 255}, {0, 128, 255}, {64, 128, 191}, {128, 128, 128}, {255, 128, 0}, {255, 128, 0},
    };
    private static final int CHROMA_U = 90;
    private static final int CHROMA_V = 200;

    private static int sRows;
    private static int sFailed;

    /** Why a row failed, found while its line was being written. */
    private static final class Problem extends Exception {
        private static final long serialVersionUID = 1L;

        Problem(String why) {
            super(why);
        }
    }

    private interface Row {
        void run(StringBuilder seen) throws Exception;
    }

    public static void main(String[] args) {
        boolean wide = true;
        for (String argument : args) {
            if (!argument.equals("--without-wide")) {
                System.err.println("usage: kernarium_image_reader [--without-wide]");
                System.exit(2);
            }
            wide = false;
        }
        if (wide) {
            row("java-rgba16f-read", seen -> readRgb(HardwareBuffer.RGBA_FP16, PixelFormat.RGBA_F16, 8, seen));
        }
        row("java-rgba8888-read", seen -> readRgb(HardwareBuffer.RGBA_8888, PixelFormat.RGBA_8888, 4, seen));
        if (wide) {
            row("java-rgba1010102-read",
                    seen -> readRgb(HardwareBuffer.RGBA_1010102, PixelFormat.RGBA_1010102, 4, seen));
        }
        row("java-yuv420-read", Main::readYuv);
        System.out.println((sFailed == 0 ? "PASS" : "FAIL") + ": " + sRows + " rows, " + sFailed + " failed");
        System.out.flush();
        System.exit(sFailed == 0 ? 0 : 1);
    }

    private static void row(String name, Row row) {
        StringBuilder seen = new StringBuilder();
        String why = null;
        try {
            row.run(seen);
        } catch (Problem problem) {
            why = problem.getMessage();
        } catch (Exception thrown) {
            why = thrown.getClass().getName() + ": " + thrown.getMessage();
        }
        sRows++;
        if (why == null) {
            System.out.println("PASS " + name + ": " + seen);
        } else {
            sFailed++;
            System.out.println("FAIL " + name + ": " + (seen.length() == 0 ? why : seen + "; " + why));
        }
        System.out.flush();
    }

    private static Image acquire(ImageReader reader) throws Exception {
        for (long waited = 0; waited <= WAIT_MILLIS; waited += 10) {
            Image image = reader.acquireNextImage();
            if (image != null) {
                return image;
            }
            Thread.sleep(10);
        }
        throw new Problem("no image reached the reader");
    }

    /** Reports the image and its planes, then requires the format, the size and the plane count. */
    private static Image.Plane[] planes(Image image, int format, int count, StringBuilder seen) throws Problem {
        seen.append("image format ").append(image.getFormat()).append(' ').append(image.getWidth()).append('x')
                .append(image.getHeight());
        Image.Plane[] planes = image.getPlanes();
        seen.append(", planes ").append(planes.length);
        for (int i = 0; i < planes.length; i++) {
            seen.append(", plane ").append(i).append(" pixel stride ").append(planes[i].getPixelStride())
                    .append(" row stride ").append(planes[i].getRowStride()).append(" length ")
                    .append(planes[i].getBuffer().capacity());
        }
        if (image.getFormat() != format || image.getWidth() != WIDTH || image.getHeight() != HEIGHT
                || planes.length != count) {
            throw new Problem("the image is not format " + format + " " + WIDTH + "x" + HEIGHT + " with " + count
                    + " planes");
        }
        return planes;
    }

    /** The plane holds rows of columns samples of sampleBytes bytes at the strides it reports. */
    private static void requireCover(Image.Plane plane, int columns, int rows, int sampleBytes) throws Problem {
        long pixel = plane.getPixelStride();
        long line = plane.getRowStride();
        long last = (rows - 1) * line + (columns - 1) * pixel + sampleBytes;
        if (pixel < sampleBytes || line < (columns - 1) * pixel + sampleBytes || plane.getBuffer().capacity() < last) {
            throw new Problem("a plane of " + columns + "x" + rows + " samples of " + sampleBytes
                    + " bytes does not fit pixel stride " + pixel + ", row stride " + line + ", length "
                    + plane.getBuffer().capacity());
        }
    }

    private static void readRgb(int hardwareFormat, int format, int bytesPerPixel, StringBuilder seen)
            throws Exception {
        // ImageReader.newInstance has no half-float case: its reader is built from the hardware buffer format.
        ImageReader reader = hardwareFormat == HardwareBuffer.RGBA_FP16
                ? new ImageReader.Builder(WIDTH, HEIGHT).setDefaultHardwareBufferFormat(hardwareFormat)
                        .setUsage(HardwareBuffer.USAGE_CPU_READ_OFTEN).setMaxImages(2).build()
                : ImageReader.newInstance(WIDTH, HEIGHT, format, 2);
        try {
            draw(reader.getSurface());
            try (Image image = acquire(reader)) {
                Image.Plane plane = planes(image, format, 1, seen)[0];
                if (plane.getPixelStride() != bytesPerPixel) {
                    throw new Problem("the pixel stride is not " + bytesPerPixel);
                }
                requireCover(plane, WIDTH, HEIGHT, bytesPerPixel);
                judgePatches(plane, hardwareFormat, seen);
            }
        } finally {
            reader.close();
        }
    }

    private static void draw(Surface surface) {
        Paint paint = new Paint();
        Canvas canvas = surface.lockCanvas(null);
        try {
            for (int i = 0; i < PATCHES.length; i++) {
                paint.setColor(Color.rgb(PATCHES[i][0], PATCHES[i][1], PATCHES[i][2]));
                canvas.drawRect(i * WIDTH / PATCHES.length, 0, (i + 1) * WIDTH / PATCHES.length, HEIGHT, paint);
            }
        } finally {
            surface.unlockCanvasAndPost(canvas);
        }
    }

    /** The colour of each patch, read at its centre of the middle row and of the last row. */
    private static void judgePatches(Image.Plane plane, int hardwareFormat, StringBuilder seen) throws Problem {
        ByteBuffer pixels = plane.getBuffer().duplicate().order(ByteOrder.nativeOrder());
        seen.append(", patches");
        String wrong = null;
        for (int line : new int[] {HEIGHT / 2, HEIGHT - 1}) {
            for (int i = 0; i < PATCHES.length; i++) {
                int x = i * WIDTH / PATCHES.length + WIDTH / (2 * PATCHES.length);
                int at = line * plane.getRowStride() + x * plane.getPixelStride();
                int[] got = new int[3];
                for (int channel = 0; channel < 3; channel++) {
                    if (hardwareFormat == HardwareBuffer.RGBA_FP16) {
                        float value = Half.toFloat(pixels.getShort(at + 2 * channel));
                        got[channel] = Math.round(Math.max(0f, Math.min(1f, value)) * 255f);
                    } else if (hardwareFormat == HardwareBuffer.RGBA_1010102) {
                        int value = (pixels.getInt(at) >>> (10 * channel)) & 0x3ff;
                        got[channel] = Math.round(value * 255f / 1023f);
                    } else {
                        got[channel] = pixels.get(at + channel) & 0xff;
                    }
                    if (wrong == null && Math.abs(got[channel] - PATCHES[i][channel]) > 1) {
                        wrong = "patch " + i + " of line " + line + " channel " + channel + " is " + got[channel]
                                + ", not " + PATCHES[i][channel];
                    }
                }
                if (line == HEIGHT / 2) {
                    seen.append(" (").append(got[0]).append(',').append(got[1]).append(',').append(got[2]).append(')');
                }
            }
        }
        if (wrong != null) {
            throw new Problem(wrong);
        }
    }

    private static int luma(int x) {
        return 16 + 40 * (x * PATCHES.length / WIDTH);
    }

    private static void readYuv(StringBuilder seen) throws Exception {
        ImageReader reader = ImageReader.newInstance(WIDTH, HEIGHT, ImageFormat.YUV_420_888, 2);
        try (ImageWriter writer = ImageWriter.newInstance(reader.getSurface(), 2)) {
            Image input = writer.dequeueInputImage();
            Image.Plane[] written = input.getPlanes();
            for (int plane = 0; plane < 3; plane++) {
                ByteBuffer pixels = written[plane].getBuffer();
                int columns = plane == 0 ? WIDTH : WIDTH / 2;
                int rows = plane == 0 ? HEIGHT : HEIGHT / 2;
                for (int y = 0; y < rows; y++) {
                    for (int x = 0; x < columns; x++) {
                        int value = plane == 0 ? luma(x) : plane == 1 ? CHROMA_U : CHROMA_V;
                        pixels.put(y * written[plane].getRowStride() + x * written[plane].getPixelStride(),
                                (byte) value);
                    }
                }
            }
            writer.queueInputImage(input);
            try (Image image = acquire(reader)) {
                judgeYuv(planes(image, ImageFormat.YUV_420_888, 3, seen), seen);
            }
        } finally {
            reader.close();
        }
    }

    private static void judgeYuv(Image.Plane[] read, StringBuilder seen) throws Problem {
        requireCover(read[0], WIDTH, HEIGHT, 1);
        requireCover(read[1], WIDTH / 2, HEIGHT / 2, 1);
        requireCover(read[2], WIDTH / 2, HEIGHT / 2, 1);
        for (int plane = 0; plane < 3; plane++) {
            ByteBuffer pixels = read[plane].getBuffer();
            int columns = plane == 0 ? WIDTH : WIDTH / 2;
            int rows = plane == 0 ? HEIGHT : HEIGHT / 2;
            for (int y = 0; y < rows; y++) {
                for (int x = 0; x < columns; x++) {
                    int got = pixels.get(y * read[plane].getRowStride() + x * read[plane].getPixelStride()) & 0xff;
                    int wanted = plane == 0 ? luma(x) : plane == 1 ? CHROMA_U : CHROMA_V;
                    if (got != wanted) {
                        throw new Problem("sample " + x + "," + y + " of plane " + plane + " is " + got + ", not "
                                + wanted);
                    }
                }
            }
        }
        seen.append(", every sample as written");
    }

    private Main() {}
}
