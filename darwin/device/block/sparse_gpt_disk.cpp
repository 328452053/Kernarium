// SPDX-License-Identifier: GPL-2.0-or-later

#include "sparse_gpt_disk.hpp"
#include "ubd_path.hpp"

#include <cerrno>
#include <stdexcept>
#include <string>
#include <system_error>
#include <utility>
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
	/* Takes over a descriptor this call opened. */
	explicit Descriptor(int descriptor) : descriptor_(descriptor) {}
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

/* How many staging names are tried when a file already has them. */
constexpr int stagingAttempts = 16;

/* The `attempt`th name beside `path` for a staging file of this call: the
 * process's own, so that no other launcher of the same disk shares it, and the
 * next one when a file has it. The file is made by this call, which only ever
 * creates it (O_EXCL, or a clone, which never replaces) and removes only a file
 * it created, so a file the caller supplied under any name, or one a crashed
 * launcher of this process id left, is never touched. */
std::filesystem::path stagingName(const std::filesystem::path &path,
				  const char *purpose, int attempt)
{
	return path.parent_path() /
	       ("." + path.filename().string() + "." + purpose + "." +
		std::to_string(getpid()) + "." + std::to_string(attempt));
}

/* A new file under a staging name, open for writing. */
std::pair<std::filesystem::path, int>
createStaged(const std::filesystem::path &path, const char *purpose)
{
	for (int attempt = 0; attempt < stagingAttempts; ++attempt) {
		auto staged = stagingName(path, purpose, attempt);
		const int descriptor = open(
			staged.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
		if (descriptor >= 0)
			return {std::move(staged), descriptor};
		if (errno != EEXIST)
			failWith(errno, "cannot create " + staged.string());
	}
	failWith(EEXIST, "no free staging name beside " + path.string());
}

Descriptor openParentDirectory(const std::filesystem::path &path)
{
	const auto directory = path.parent_path().empty()
		? std::filesystem::path{"."} : path.parent_path();
	return Descriptor(directory, O_RDONLY | O_DIRECTORY);
}

void flushDirectory(const std::filesystem::path &path)
{
	const auto descriptor = openParentDirectory(path);
	(void)fsync(descriptor.get());
}

void writeDisk(const Descriptor &disk, const GptImage &image,
	       const std::string &label)
{
	android::writeGpt(disk.get(), image);
	if (fsync(disk.get()) != 0)
		failWith(errno, "cannot flush the " + label);
}

void requireRange(const SparseGptDisk &kind, std::uint64_t gib)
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

std::uint32_t capacityOfSize(const SparseGptDisk &kind, std::uint64_t bytes)
{
	if (bytes % gibibyte != 0)
		throw std::invalid_argument(
			"the " + kind.label + " is not a whole number of GiB");
	const auto gib = bytes / gibibyte;
	/* Compared as the 64-bit count it is: narrowed first, a size of 2^32 GiB and
	 * more would wrap into the range. */
	requireRange(kind, gib);
	return static_cast<std::uint32_t>(gib);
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
	const auto gib = capacityOfSize(
		kind, static_cast<std::uint64_t>(details.st_size));
	const File disk(path);
	android::verifyGpt(disk, kind.table(gib, &disk), "the " + kind.label);
	return gib;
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
	auto [staged, descriptor] = createStaged(path, "new");
	Descriptor disk(descriptor);
	try {
		if (ftruncate(disk.get(), static_cast<off_t>(image.diskBytes)) != 0)
			failWith(errno, "cannot size the " + kind.label);
		if (kind.initialPayload)
			kind.initialPayload(disk.get());
		writeDisk(disk, image, kind.label);
		disk.closeChecked("cannot close the " + kind.label);
		const auto directory = openParentDirectory(path);
		/* link() never replaces: a disk another launcher created first
		 * wins. */
		if (link(staged.c_str(), path.c_str()) != 0)
			failWith(errno, "cannot create " + path.string());
		(void)unlink(staged.c_str());
		(void)fsync(directory.get());
	} catch (...) {
		(void)unlink(staged.c_str());
		throw;
	}
}

namespace {

/* What a grow writes: the tables of the grown disk and of the disk as it is, for
 * the old backup that becomes the grown partition's to clear. */
struct GrowPlan {
	GptImage grown;
	GptImage oldBackup;
};

/* Checks that `path` is a valid disk smaller than `gib`, that no guest holds it,
 * and builds both sets of tables from the identifiers the disk carries. */
GrowPlan planGrow(const SparseGptDisk &kind, const std::filesystem::path &path,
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
	/* The identifiers a disk carries stay the same across the grow. */
	const File disk(path);
	return {kind.table(gib, &disk), kind.table(current, &disk)};
}

/* Sizes the file at `target` to the grown disk and writes the grown tables. */
void writeGrown(const SparseGptDisk &kind, const std::filesystem::path &target,
		const GrowPlan &plan)
{
	Descriptor disk(target, O_WRONLY | O_NOFOLLOW);
	if (ftruncate(disk.get(), static_cast<off_t>(plan.grown.diskBytes)) != 0)
		failWith(errno, "cannot size the " + kind.label);
	/* The old backup tables lie in what becomes the last partition; zero them so
	 * the grown partition carries no stale table. The new tables go first, so a
	 * disk is never left without a backup. */
	writeDisk(disk, plan.grown, kind.label);
	const std::vector<std::byte> zeros(plan.oldBackup.entries.size() +
					   sectorSize);
	android::writeAll(disk.get(), plan.oldBackup.backupEntriesLba() * sectorSize,
			  zeros);
	if (fsync(disk.get()) != 0)
		failWith(errno, "cannot flush the " + kind.label);
	disk.closeChecked("cannot close the " + kind.label);
}

} // namespace

void growDiskInPlace(const SparseGptDisk &kind,
		     const std::filesystem::path &path, std::uint32_t gib)
{
	const auto plan = planGrow(kind, path, gib);
	writeGrown(kind, path, plan);
	flushDirectory(path);
}

void growDisk(const SparseGptDisk &kind, const std::filesystem::path &path,
	      std::uint32_t gib)
{
	const auto plan = planGrow(kind, path, gib);

	/* Build the grow on a clone and publish it by rename. Only kinds that
	 * permit in-place growth can fall back when the volume cannot clone. */
	std::filesystem::path staged;
	bool cloned = false;
	for (int attempt = 0; attempt < stagingAttempts && !cloned; ++attempt) {
		staged = stagingName(path, "grow", attempt);
		if (clonefile(path.c_str(), staged.c_str(), CLONE_NOFOLLOW) == 0) {
			cloned = true;
		} else if (errno == ENOTSUP) {
			if (kind.requireCloneForGrowth)
				failWith(ENOTSUP, "cannot grow the " + kind.label +
					" on a volume without file cloning");
			writeGrown(kind, path, plan);
			flushDirectory(path);
			return;
		} else if (errno != EEXIST) {
			failWith(errno, "cannot clone the " + kind.label);
		}
	}
	if (!cloned)
		failWith(EEXIST, "no free staging name beside " + path.string());
	try {
		writeGrown(kind, staged, plan);
		/* No operation that reports failure should follow publication. */
		const auto directory = openParentDirectory(path);
		if (rename(staged.c_str(), path.c_str()) != 0)
			failWith(errno, "cannot replace " + path.string());
		(void)fsync(directory.get());
	} catch (...) {
		(void)unlink(staged.c_str());
		throw;
	}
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
