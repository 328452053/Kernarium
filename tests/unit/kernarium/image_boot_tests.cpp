// SPDX-License-Identifier: GPL-2.0-or-later

#include "KernariumImageBoot.hpp"
#include "named_tests.hpp"
#include "require.hpp"
#include "scratch_directory.hpp"

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <limits>
#include <string>
#include <vector>

#include <unistd.h>

namespace {

using namespace kernarium::imageboot;
using uml::testing::require;

namespace fs = std::filesystem;

/* A request of the current layout that states nothing. */
kernarium_runtime_boot empty()
{
    kernarium_runtime_boot boot {};
    boot.struct_size = static_cast<std::uint32_t>(sizeof(boot));
    return boot;
}

/* A complete image request over these paths. */
kernarium_runtime_boot imageRequest(const char* image, const char* disk)
{
    auto boot = empty();
    boot.image_path = image;
    boot.data_disk_path = disk;
    return boot;
}

std::string refusal(const kernarium_runtime_boot& boot, unsigned accepted)
{
    return refusalFor(shapesOf(boot), accepted);
}

bool contains(const std::string& text, const char* part)
{
    return text.find(part) != std::string::npos;
}

void aRequestIsOfTheShapeItsPathsFillIn()
{
    require(shapesOf(empty()) == 0U);
    auto boot = empty();
    boot.rootfs_path = "/r";
    require(shapesOf(boot) == linuxShape);
    boot = empty();
    boot.overlay_path = "/o";
    require(shapesOf(boot) == linuxShape);
    boot = empty();
    boot.android_release_path = "/a";
    require(shapesOf(boot) == androidShape);
    boot = empty();
    boot.android_data_disk_path = "/d";
    require(shapesOf(boot) == androidShape);
    /* Any one image field is the image shape; the rest is the reading's. */
    boot = empty();
    boot.image_path = "/i";
    require(shapesOf(boot) == imageShape);
    boot = empty();
    boot.image_init = "/init";
    require(shapesOf(boot) == imageShape);
    boot = empty();
    boot.data_disk_path = "/d";
    require(shapesOf(boot) == imageShape);
    boot = empty();
    boot.seed_path = "/s";
    require(shapesOf(boot) == imageShape);
    boot = empty();
    boot.data_gib = 32;
    require(shapesOf(boot) == imageShape);
    /* The words a Linux guest has always ignored state no shape. */
    boot = empty();
    boot.android_data_gib = 8;
    boot.android_boot_mode = 2;
    boot.android_adb_public_key = "key";
    boot.android_time_zone = "Asia/Tokyo";
    boot.width = 10;
    boot.use_jit = 1;
    require(shapesOf(boot) == 0U);
}

void aRequestThatEndsBeforeTheImageFieldsStatesNone()
{
    /* An older caller's request is shorter than the fields, and the bytes past
     * its struct_size are not its own. */
    auto boot = imageRequest("/image", "/data");
    boot.rootfs_path = "/rootfs";
    boot.overlay_path = "/overlay";
    boot.struct_size = static_cast<std::uint32_t>(bootSizeBeforeImage);
    require(shapesOf(boot) == linuxShape);
    boot.struct_size = static_cast<std::uint32_t>(
        offsetof(kernarium_runtime_boot, image_path) + sizeof(boot.image_path));
    require(shapesOf(boot) == (linuxShape | imageShape));
    /* Covering image_path alone states no data disk. */
    std::string error;
    require(!readImageRequest(boot, error));
    require(contains(error, "image_path and data_disk_path"));
    boot.struct_size = static_cast<std::uint32_t>(sizeof(boot));
    require(readImageRequest(boot, error).has_value());
}

void theLayoutIsTheDocumentedOne()
{
    /* Appended in this order, at the end, which is what makes struct_size the
     * only gate an older caller needs. */
    require(offsetof(kernarium_runtime_boot, image_path) <
            offsetof(kernarium_runtime_boot, image_init));
    require(offsetof(kernarium_runtime_boot, image_init) <
            offsetof(kernarium_runtime_boot, data_disk_path));
    require(offsetof(kernarium_runtime_boot, data_disk_path) <
            offsetof(kernarium_runtime_boot, data_gib));
    require(offsetof(kernarium_runtime_boot, data_gib) <
            offsetof(kernarium_runtime_boot, seed_path));
    require(offsetof(kernarium_runtime_boot, android_safe_mode) <
            offsetof(kernarium_runtime_boot, image_path));
    require(KERNARIUM_RUNTIME_API_VERSION >= 50U);
}

void everyWrongCombinationOfShapesIsRefusedAndSaysWhy()
{
    /* The accepted shapes pass, and only theirs. */
    auto boot = empty();
    boot.rootfs_path = "/r";
    boot.overlay_path = "/o";
    require(refusal(boot, linuxRuntimeShapes).empty());
    boot = imageRequest("/i", "/d");
    require(refusal(boot, linuxRuntimeShapes).empty());
    boot = empty();
    boot.android_release_path = "/a";
    boot.android_data_disk_path = "/d";
    require(refusal(boot, androidRuntimeShapes).empty());

    /* None. */
    require(contains(refusal(empty(), linuxRuntimeShapes), "no boot"));
    require(contains(refusal(empty(), androidRuntimeShapes), "no boot"));

    /* Two shapes, whichever pair, whatever the runtime. */
    for (const unsigned accepted : {linuxRuntimeShapes, androidRuntimeShapes}) {
        boot = imageRequest("/i", "/d");
        boot.rootfs_path = "/r";
        require(contains(refusal(boot, accepted), "mixes"));
        require(contains(refusal(boot, accepted), "Linux"));
        require(contains(refusal(boot, accepted), "image"));
        boot = imageRequest("/i", "/d");
        boot.android_release_path = "/a";
        require(contains(refusal(boot, accepted), "mixes"));
        require(contains(refusal(boot, accepted), "Android"));
        boot = empty();
        boot.overlay_path = "/o";
        boot.android_data_disk_path = "/d";
        require(contains(refusal(boot, accepted), "mixes"));
        /* One word of each of the three. */
        boot = empty();
        boot.rootfs_path = "/r";
        boot.android_release_path = "/a";
        boot.data_gib = 32;
        require(contains(refusal(boot, accepted), "mixes"));
    }

    /* A shape this runtime does not boot. */
    boot = imageRequest("/i", "/d");
    require(contains(refusal(boot, androidRuntimeShapes), "does not boot"));
    require(contains(refusal(boot, androidRuntimeShapes), "image"));
    boot = empty();
    boot.rootfs_path = "/r";
    require(contains(refusal(boot, androidRuntimeShapes), "does not boot"));
    boot = empty();
    boot.android_release_path = "/a";
    require(contains(refusal(boot, linuxRuntimeShapes), "does not boot"));
    require(contains(refusal(boot, linuxRuntimeShapes), "Android"));
}

void aCompleteImageRequestIsRead()
{
    std::string error;
    auto boot = imageRequest("/data/image.erofs", "/data/disk.img");
    auto request = readImageRequest(boot, error);
    require(request && error.empty());
    require(request->image == "/data/image.erofs");
    require(request->dataDisk == "/data/disk.img");
    require(request->init.empty() && request->seed.empty() &&
            request->dataGiB == 0U);

    boot.image_init = "/usr/local/libexec/kernarium-init";
    boot.seed_path = "/data/seed.erofs";
    boot.data_gib = 48;
    request = readImageRequest(boot, error);
    require(request.has_value());
    require(request->init == "/usr/local/libexec/kernarium-init");
    require(request->seed == "/data/seed.erofs");
    require(request->dataGiB == 48U);
}

void aPathTheCommandLineCannotCarryIsRefusedByName()
{
    std::string error;
    const std::string tooLong = "/" + std::string(maximumPathLength + 8U, 'a');
    for (const char* bad : {"", "relative/image.erofs", "/a b/image", "/a\tb",
                            "/a:b", "/a,b", "/a\"b", "/a\nb", "/a\xa0z"}) {
        auto boot = imageRequest(bad, "/data/disk.img");
        require(!readImageRequest(boot, error));
        require(contains(error, "image_path"));
        boot = imageRequest("/data/image.erofs", bad);
        require(!readImageRequest(boot, error));
        require(contains(error, "data_disk_path"));
        boot = imageRequest("/data/image.erofs", "/data/disk.img");
        boot.seed_path = bad;
        require(!readImageRequest(boot, error));
        require(contains(error, "seed_path"));
    }
    auto boot = imageRequest(tooLong.c_str(), "/data/disk.img");
    require(!readImageRequest(boot, error));
    require(contains(error, "image_path"));
    boot = imageRequest("/data/image.erofs", tooLong.c_str());
    require(!readImageRequest(boot, error));
    require(contains(error, "data_disk_path"));
}

void bothDisksAreRequired()
{
    std::string error;
    auto boot = empty();
    boot.image_path = "/image";
    require(!readImageRequest(boot, error));
    require(contains(error, "image_path and data_disk_path"));
    boot = empty();
    boot.data_disk_path = "/disk";
    boot.data_gib = 32;
    require(!readImageRequest(boot, error));
    boot = empty();
    boot.seed_path = "/seed";
    boot.image_init = "/init";
    require(!readImageRequest(boot, error));
}

void anInitIsAnAbsolutePathTheCommandLineCarries()
{
    std::string error;
    auto boot = imageRequest("/image", "/disk");
    for (const char* good : {"/init", "/sbin/init", "/usr/local/libexec/kernarium-init",
                             "/a_b-c.d"}) {
        boot.image_init = good;
        require(readImageRequest(boot, error).has_value());
    }
    const std::string tooLong = "/" + std::string(maximumInitLength, 'i');
    for (const char* bad : {"", "init", "./init", "/a b", "/a\tb", "/a\"b",
                            "/a\nb", "/a\x7f", "/a\xc3\xa9"}) {
        boot.image_init = bad;
        require(!readImageRequest(boot, error));
        require(contains(error, "image_init"));
    }
    boot.image_init = tooLong.c_str();
    require(!readImageRequest(boot, error));
    require(contains(error, "image_init"));
    /* None is the kernel's own search. */
    boot.image_init = nullptr;
    const auto request = readImageRequest(boot, error);
    require(request && request->init.empty());
}

void aCapacityOutsideTheRangeIsRefused()
{
    std::string error;
    auto boot = imageRequest("/image", "/disk");
    for (const std::uint32_t good : {0U, 16U, 17U, 32U, 2047U, 2048U}) {
        boot.data_gib = good;
        const auto request = readImageRequest(boot, error);
        require(request && request->dataGiB == good);
    }
    for (const std::uint32_t bad : {1U, 4U, 15U, 2049U, 4096U,
                                    std::numeric_limits<std::uint32_t>::max()}) {
        boot.data_gib = bad;
        require(!readImageRequest(boot, error));
        require(contains(error, "data_gib"));
        require(contains(error, std::to_string(bad).c_str()));
    }
    /* The request's range sits inside what the library makes, whose lower end
     * keeps a disk another launcher made. */
    require(minimumDataGiB == 16 && maximumDataGiB == 2048 &&
            defaultDataGiB == 32);
}

void oneFileIsNotTwoDisks()
{
    std::string error;
    auto boot = imageRequest("/data/x", "/data/x");
    require(!readImageRequest(boot, error));
    require(contains(error, "three different files"));
    boot = imageRequest("/data/image", "/data/./sub/../image");
    require(!readImageRequest(boot, error));
    boot = imageRequest("/data/image", "/data/disk");
    boot.seed_path = "/data/image";
    require(!readImageRequest(boot, error));
    boot.seed_path = "/data/disk";
    require(!readImageRequest(boot, error));
    boot.seed_path = "/data/seed";
    require(readImageRequest(boot, error).has_value());

    /* A link or a second name of an existing file is the same file. */
    const uml::testing::ScratchSubdirectory scratch {"uml-image-boot-tests.XXXXXX"};
    const auto image = scratch.path() / "image.erofs";
    {
        std::ofstream stream {image};
        stream << "x";
    }
    const auto link = scratch.path() / "link.img";
    const auto hard = scratch.path() / "hard.img";
    fs::create_symlink(image, link);
    fs::create_hard_link(image, hard);
    boot = imageRequest(image.c_str(), link.c_str());
    require(!readImageRequest(boot, error));
    boot = imageRequest(image.c_str(), hard.c_str());
    require(!readImageRequest(boot, error));
    boot = imageRequest(image.c_str(), (scratch.path() / "disk.img").c_str());
    boot.seed_path = hard.c_str();
    require(!readImageRequest(boot, error));
}

void theImageAndTheSeedMustExist()
{
    const uml::testing::ScratchSubdirectory scratch {"uml-image-boot-tests.XXXXXX"};
    const auto image = scratch.path() / "image.erofs";
    const auto seed = scratch.path() / "seed.erofs";
    const auto disk = scratch.path() / "disk.img";
    std::string error;
    auto boot = imageRequest(image.c_str(), disk.c_str());
    auto request = readImageRequest(boot, error);
    require(request.has_value());
    require(contains(missingInput(*request), "image"));
    require(contains(missingInput(*request), image.c_str()));
    /* A directory is no image. */
    fs::create_directory(image);
    require(contains(missingInput(*request), "image"));
    fs::remove(image);
    {
        std::ofstream stream {image};
        stream << "x";
    }
    require(missingInput(*request).empty());
    /* The data disk is the library's: absent is fine. */
    require(!fs::exists(disk));

    boot.seed_path = seed.c_str();
    request = readImageRequest(boot, error);
    require(request.has_value());
    require(contains(missingInput(*request), "seed"));
    {
        std::ofstream stream {seed};
        stream << "x";
    }
    require(missingInput(*request).empty());
}

void theKernelArgumentsNameTheThreeDisksInOrder()
{
    ImageRequest request;
    request.image = "/i/image.erofs";
    request.dataDisk = "/d/data.img";
    auto arguments = kernelArguments(request);
    require((arguments == std::vector<std::string> {
        "console=ttyS0", "ubd0rc=/i/image.erofs", "ubd1=/d/data.img",
        "root=/dev/ubda", "rootfstype=erofs", "ro"}));
    request.init = "/sbin/init";
    request.seed = "/s/seed.erofs";
    arguments = kernelArguments(request);
    require((arguments == std::vector<std::string> {
        "console=ttyS0", "ubd0rc=/i/image.erofs", "ubd1=/d/data.img",
        "ubd2rc=/s/seed.erofs", "root=/dev/ubda", "rootfstype=erofs", "ro",
        "init=/sbin/init"}));
}

} // namespace

int main()
{
    static constexpr uml::testing::NamedTest tests[] = {
        {"a-request-is-of-the-shape-its-paths-fill-in",
         aRequestIsOfTheShapeItsPathsFillIn},
        {"a-request-that-ends-before-the-image-fields-states-none",
         aRequestThatEndsBeforeTheImageFieldsStatesNone},
        {"the-layout-is-the-documented-one", theLayoutIsTheDocumentedOne},
        {"every-wrong-combination-of-shapes-is-refused-and-says-why",
         everyWrongCombinationOfShapesIsRefusedAndSaysWhy},
        {"a-complete-image-request-is-read", aCompleteImageRequestIsRead},
        {"a-path-the-command-line-cannot-carry-is-refused-by-name",
         aPathTheCommandLineCannotCarryIsRefusedByName},
        {"both-disks-are-required", bothDisksAreRequired},
        {"an-init-is-an-absolute-path-the-command-line-carries",
         anInitIsAnAbsolutePathTheCommandLineCarries},
        {"a-capacity-outside-the-range-is-refused",
         aCapacityOutsideTheRangeIsRefused},
        {"one-file-is-not-two-disks", oneFileIsNotTwoDisks},
        {"the-image-and-the-seed-must-exist", theImageAndTheSeedMustExist},
        {"the-kernel-arguments-name-the-three-disks-in-order",
         theKernelArgumentsNameTheThreeDisksInOrder},
    };
    return uml::testing::runNamedTests(tests);
}
