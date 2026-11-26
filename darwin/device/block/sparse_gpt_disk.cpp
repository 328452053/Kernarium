// SPDX-License-Identifier: GPL-2.0-or-later

#include "sparse_gpt_disk.hpp"
#include "ubd_path.hpp"

#include <cerrno>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#include <fcntl.h>
#include <sys/clonefile.h>
#include <sys/stat.h>
#include <unistd.h>

namespace uml::block {
namespace {

using android::File;
using android::GptImage;
using android::gibibyte;
using android::sectorSize;

[[noreturn]] void failWith(int error, const std::string &what)
{
	throw std::system_error(error, std::generic_category(), what);
}

class Descriptor final {
public:
	Descriptor(const std::filesystem::path &path, int flags, mode_t mode = 0)
		: descriptor_(open(path.c_str(), flags, mode))
	{
		if (descriptor_ < 0)
			failWith(errno, "cannot open " + path.string());
	}
	~Descriptor()
	{
		if (descriptor_ >= 0)
			(void)close(descriptor_);
	}
	Descriptor(const Descriptor &) = delete;
	Descriptor &operator=(const Descriptor &) = delete;

	int get() const noexcept { return descriptor_; }

	void closeChecked(const std::string &what)
	{
		const int result = close(descriptor_);
		descriptor_ = -1;
		if (result != 0)
			failWith(errno, what);
	}

private:
	int descriptor_;
};

/* A temporary name beside `path` that no other launcher of the same disk
 * shares. */
std::filesystem::path siblingName(const std::filesystem::path &path,
				  const char *purpose)
{
	return path.parent_path() /
	       ("." + path.filename().string() + "." + purpose + "." +
		std::to_string(getpid()));
}

void flushDirectory(const std::filesystem::path &path)
{
	const auto directory = path.parent_path().empty()
		? std::filesystem::path{"."} : path.parent_path();
	Descriptor descriptor(directory, O_RDONLY | O_DIRECTORY);
	(void)fsync(descriptor.get());
}

void writeDisk(const Descriptor &disk, const GptImage &image,
	       const std::string &label)
{
	android::writeGpt(disk.get(), image);
	if (fsync(disk.get()) != 0)
		failWith(errno, "cannot flush the " + label);
}

void requireRange(const SparseGptDisk &kind, std::uint32_t gib)
{
	if (gib < kind.minimumGiB || gib > kind.maximumGiB)
		throw std::invalid_argument(
			"the " + kind.label + " capacity is outside its range of " +
			std::to_string(kind.minimumGiB) + " through " +
			std::to_string(kind.maximumGiB) + " GiB");
}

} // namespace

bool lockedByAnotherProcess(const std::filesystem::path &path)
{
	Descriptor descriptor(path, O_RDONLY);
	struct flock request {};
	request.l_type = F_WRLCK;
	request.l_whence = SEEK_SET;
	if (fcntl(descriptor.get(), F_GETLK, &request) != 0)
		failWith(errno, "cannot query the locks of " + path.string());
	return request.l_type != F_UNLCK;
}

std::uint32_t validateDisk(const SparseGptDisk &kind,
			   const std::filesystem::path &path)
{
	struct stat details {};
	if (lstat(path.c_str(), &details) != 0)
		throw std::invalid_argument("the " + kind.label +
					    " is missing: " + path.string());
	if (!S_ISREG(details.st_mode))
		throw std::invalid_argument("the " + kind.label +
					    " is not a regular file");
	if (access(path.c_str(), R_OK | W_OK) != 0)
		throw std::invalid_argument("the " + kind.label +
					    " is not writable");
	if (!usable_ubd_path(path.native()))
		throw std::invalid_argument(
			kind.label + " path is unusable as a UBD device");
	const auto bytes = static_cast<std::uint64_t>(details.st_size);
	if (bytes % gibibyte != 0)
		throw std::invalid_argument(
			"the " + kind.label + " is not a whole number of GiB");
	const auto gib = bytes / gibibyte;
	requireRange(kind, static_cast<std::uint32_t>(gib));
	const File disk(path);
	android::verifyGpt(disk, kind.table(static_cast<std::uint32_t>(gib), &disk),
			   "the " + kind.label);
	return static_cast<std::uint32_t>(gib);
}

void createDisk(const SparseGptDisk &kind, const std::filesystem::path &path,
		std::uint32_t gib)
{
	if (!usable_ubd_path(path.native()))
		throw std::invalid_argument(
			kind.label + " path is unusable as a UBD device");
	requireRange(kind, gib);
	const auto image = kind.table(gib, nullptr);
	struct stat existing {};
	if (lstat(path.c_str(), &existing) == 0)
		failWith(EEXIST, "the " + kind.label + " exists: " + path.string());
	const auto staged = siblingName(path, "new");
	(void)unlink(staged.c_str());
	try {
		Descriptor disk(staged, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
		if (ftruncate(disk.get(), static_cast<off_t>(image.diskBytes)) != 0)
			failWith(errno, "cannot size the " + kind.label);
		if (kind.initialPayload)
			kind.initialPayload(disk.get());
		writeDisk(disk, image, kind.label);
		disk.closeChecked("cannot close the " + kind.label);
		/* link() never replaces: a disk another launcher created first
		 * wins. */
		if (link(staged.c_str(), path.c_str()) != 0)
			failWith(errno, "cannot create " + path.string());
	} catch (...) {
		(void)unlink(staged.c_str());
		throw;
	}
	(void)unlink(staged.c_str());
	flushDirectory(path);
}

void growDisk(const SparseGptDisk &kind, const std::filesystem::path &path,
	      std::uint32_t gib)
{
	const auto current = validateDisk(kind, path);
	if (gib <= current)
		throw std::invalid_argument(
			"the " + kind.label + " only grows: " + std::to_string(current) +
			" GiB now, " + std::to_string(gib) + " GiB requested");
	if (lockedByAnotherProcess(path))
		throw std::runtime_error("the " + kind.label + " is in use");
	requireRange(kind, gib);
	GptImage grown;
	GptImage oldBackup;
	{
		/* The identifiers a disk carries stay the same across the grow. */
		const File disk(path);
		grown = kind.table(gib, &disk);
		oldBackup = kind.table(current, &disk);
	}

	const auto staged = siblingName(path, "grow");
	(void)unlink(staged.c_str());
	const bool cloned = clonefile(path.c_str(), staged.c_str(), 0) == 0;
	const auto &target = cloned ? staged : path;
	try {
		Descriptor disk(target, O_WRONLY | O_NOFOLLOW);
		if (ftruncate(disk.get(), static_cast<off_t>(grown.diskBytes)) != 0)
			failWith(errno, "cannot size the " + kind.label);
		/* The old backup tables lie in what becomes the last partition;
		 * zero them so the grown partition carries no stale table. The new
		 * tables go first, so a disk is never left without a backup. */
		writeDisk(disk, grown, kind.label);
		const std::vector<std::byte> zeros(oldBackup.entries.size() +
						   sectorSize);
		android::writeAll(disk.get(), oldBackup.backupEntriesLba() * sectorSize,
				  zeros);
		if (fsync(disk.get()) != 0)
			failWith(errno, "cannot flush the " + kind.label);
		disk.closeChecked("cannot close the " + kind.label);
		if (cloned && rename(staged.c_str(), path.c_str()) != 0)
			failWith(errno, "cannot replace " + path.string());
	} catch (...) {
		if (cloned)
			(void)unlink(staged.c_str());
		throw;
	}
	flushDirectory(path);
}

PreparedDisk prepareDisk(const SparseGptDisk &kind,
			 const std::filesystem::path &path, std::uint32_t gib,
			 std::uint32_t defaultGiB)
{
	struct stat details {};
	if (lstat(path.c_str(), &details) != 0) {
		if (errno != ENOENT)
			failWith(errno, "cannot inspect " + path.string());
		const auto capacity = gib == 0 ? defaultGiB : gib;
		createDisk(kind, path, capacity);
		return {DiskChange::created, capacity};
	}
	const auto current = validateDisk(kind, path);
	/* A disk never shrinks: a request it already meets keeps it. */
	if (gib <= current)
		return {DiskChange::none, current};
	growDisk(kind, path, gib);
	return {DiskChange::grown, gib};
}

} // namespace uml::block
