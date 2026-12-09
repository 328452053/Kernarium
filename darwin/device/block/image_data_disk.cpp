// SPDX-License-Identifier: GPL-2.0-or-later

#include "image_data_disk.hpp"
#include "ubd_path.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cstddef>
#include <stdexcept>
#include <system_error>

#include <stdlib.h>

namespace uml::block {
namespace {

constexpr std::uint32_t entryCount = 128;

/* A random version 4 GUID, in the byte order a GPT stores it. */
android::Guid randomGuid()
{
	std::array<std::uint8_t, 16> canonical {};
	arc4random_buf(canonical.data(), canonical.size());
	canonical[6] = static_cast<std::uint8_t>((canonical[6] & 0x0fU) | 0x40U);
	canonical[8] = static_cast<std::uint8_t>((canonical[8] & 0x3fU) | 0x80U);
	android::Guid guid;
	guid.bytes = {canonical[3], canonical[2], canonical[1], canonical[0],
		      canonical[5], canonical[4], canonical[7], canonical[6],
		      canonical[8], canonical[9], canonical[10], canonical[11],
		      canonical[12], canonical[13], canonical[14], canonical[15]};
	return guid;
}

/* The identifiers a disk carries: the disk's in its primary header, the
 * partition's in the first entry. */
void readIdentifiers(const android::File &disk, android::Guid &diskGuid,
		     android::Guid &partitionGuid)
{
	const auto read = [&disk](std::uint64_t offset, android::Guid &guid) {
		std::array<std::byte, 16> raw {};
		disk.read(offset, raw);
		for (std::size_t index = 0; index < raw.size(); ++index)
			guid.bytes[index] = std::to_integer<std::uint8_t>(raw[index]);
	};
	read(android::sectorSize + 56U, diskGuid);
	read(2U * android::sectorSize + 16U, partitionGuid);
}

/* sgdisk states the end of the protective partition as a cylinder, head and
 * sector of 255 heads and 63 sectors where the disk is small enough to have
 * one (under 8 GiB: 1024 cylinders), and as 0xffffff otherwise, which is what
 * the shared builder always writes. */
void protectiveEndAddress(android::GptImage &image)
{
	constexpr std::uint64_t heads = 255;
	constexpr std::uint64_t sectorsPerTrack = 63;
	constexpr std::uint64_t cylinders = 1024;
	const std::uint64_t last = image.sectorCount() - 1U;
	if (last >= heads * sectorsPerTrack * cylinders)
		return;
	const std::uint64_t cylinder = last / (heads * sectorsPerTrack);
	const std::uint64_t head = last % (heads * sectorsPerTrack) / sectorsPerTrack;
	const std::uint64_t sector = last % sectorsPerTrack;
	/* The partition entry starts at byte 446; its end address is bytes 5-7. */
	auto *end = image.protectiveMbr.data() + 446 + 5;
	end[0] = static_cast<std::byte>(head);
	end[1] = static_cast<std::byte>((sector + 1U) + (cylinder >> 8U) * 64U);
	end[2] = static_cast<std::byte>(cylinder & 0xffU);
}

} // namespace

android::GptImage imageDataGpt(std::uint32_t gib, const android::Guid &diskGuid,
			       const android::Guid &partitionGuid)
{
	if (gib < imageDataMinimumGiB || gib > imageDataMaximumGiB)
		throw std::invalid_argument(
			"the data disk capacity is outside its range");
	const std::uint64_t diskBytes = static_cast<std::uint64_t>(gib) *
					android::gibibyte;
	/* Both tables of 128 entries, the protective MBR and both headers. */
	constexpr std::uint64_t tableSectors = entryCount * android::gptEntrySize /
					       android::sectorSize;
	const std::uint64_t lastUsable =
		diskBytes / android::sectorSize - tableSectors - 2U;
	const android::GptPartition partition {
		.name = std::string{imageDataPartitionName},
		.offset = imageDataFirstSector * android::sectorSize,
		.size = (lastUsable - imageDataFirstSector + 1U) * android::sectorSize,
		/* Linux filesystem data, sgdisk's 8300. */
		.type = android::parseGuid("0fc63daf-8483-4772-8e79-3d69d8477de4"),
		.unique = partitionGuid,
	};
	auto image = android::buildGpt(diskBytes, entryCount, diskGuid,
				       std::span{&partition, 1});
	protectiveEndAddress(image);
	return image;
}

SparseGptDisk imageDataDiskKind()
{
	return {
		.label = "data disk",
		.minimumGiB = imageDataMinimumGiB,
		.maximumGiB = imageDataMaximumGiB,
		.table = [](std::uint32_t gib, const android::File *existing) {
			android::Guid diskGuid;
			android::Guid partitionGuid;
			if (existing != nullptr)
				readIdentifiers(*existing, diskGuid, partitionGuid);
			else {
				diskGuid = randomGuid();
				partitionGuid = randomGuid();
			}
			return imageDataGpt(gib, diskGuid, partitionGuid);
		},
		.initialPayload = [](int descriptor) {
			android::writeAll(
				descriptor, imageDataMarkerOffset,
				std::as_bytes(std::span{imageDataMarker.data(),
							imageDataMarker.size()}));
		},
		.requireCloneForGrowth = true,
	};
}

std::uint32_t validateImageDataDisk(const std::filesystem::path &path)
{
	return validateDisk(imageDataDiskKind(), path);
}

PreparedDisk prepareImageDataDisk(const std::filesystem::path &path,
				  std::uint32_t gib)
{
	if (!usable_ubd_path(path.native()))
		throw std::invalid_argument("data disk path is unusable as a UBD device");
	if (gib != 0 && (gib < imageDataMinimumGiB || gib > imageDataMaximumGiB))
		throw std::invalid_argument("the data disk capacity is outside its range");

	try {
		const auto prepared = prepareDisk(
			imageDataDiskKind(), path, gib, imageDataDefaultGiB);
		if (prepared.change == DiskChange::none && lockedByAnotherProcess(path))
			throw std::runtime_error("the data disk is in use");
		return prepared;
	} catch (const std::system_error &error) {
		const auto code = error.code();
		const bool noSpace = code == std::errc::no_space_on_device ||
			code == std::error_code(EDQUOT, std::generic_category());
		throw ImageDataDiskError(noSpace ? ImageDataDiskFailure::noSpace :
			ImageDataDiskFailure::unusable, error.what());
	} catch (const std::invalid_argument &error) {
		throw ImageDataDiskError(ImageDataDiskFailure::unusable, error.what());
	} catch (const std::runtime_error &error) {
		throw ImageDataDiskError(ImageDataDiskFailure::unusable, error.what());
	}
}

} // namespace uml::block
