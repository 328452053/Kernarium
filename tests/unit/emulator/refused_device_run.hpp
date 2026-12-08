// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include "platform/descriptor.hpp"
#include "require.hpp"
#include "uml/emulator.h"

#include <array>
#include <cerrno>
#include <cstdio>
#include <fcntl.h>
#include <libproc.h>
#include <span>
#include <string>
#include <sys/socket.h>
#include <unistd.h>
#include <vector>

namespace uml::testing {

inline int open_descriptor_count()
{
	// A fixed buffer suffices for these processes. Fail on possible truncation.
	std::array<proc_fdinfo, 512> descriptors{};
	const int bytes = proc_pidinfo(getpid(), PROC_PIDLISTFDS, 0,
		descriptors.data(), sizeof(descriptors));
	require(bytes > 0 && static_cast<std::size_t>(bytes) < sizeof(descriptors),
		"could not count the test process's descriptors");
	return bytes / static_cast<int>(sizeof(proc_fdinfo));
}

/* Supply the same argv form as the in-process vhost-user service. Keep the
 * peers open while counting, so its endpoint closures cannot mask a leak. */
inline int refused_device_run(uml_emulator *emulator,
	std::span<const char *const> arguments,
	const char *const environment[] = nullptr,
	void (*before_run)() = nullptr)
{
	const int before = open_descriptor_count();
	std::array<platform::UniqueDescriptor, 2> peers;
	std::array<platform::UniqueDescriptor, 2> guest_ends;
	std::array<std::string, 2> device_arguments;
	std::vector<const char *> argv(arguments.begin(), arguments.end());
	for (std::size_t index = 0; index < peers.size(); ++index) {
		int sockets[2]{};
		require(socketpair(AF_UNIX, SOCK_STREAM, 0, sockets) == 0,
			"could not open the device socketpair");
		peers[index].reset(sockets[0]);
		guest_ends[index].reset(sockets[1]);
		device_arguments[index] = "virtio_uml.device=fd=" +
			std::to_string(sockets[1]) + ":" + std::to_string(index + 1);
		argv.push_back(device_arguments[index].c_str());
	}
	std::array<int, 2> transferred{};
	for (std::size_t index = 0; index < guest_ends.size(); ++index)
		transferred[index] = guest_ends[index].release();
	if (before_run != nullptr)
		before_run();
	const int status = uml_emulator_run(emulator, static_cast<int>(argv.size()),
		argv.data(), environment);
	for (auto &peer : peers)
		peer.reset();
	const int after = open_descriptor_count();
	bool all_closed = true;
	for (const int fd : transferred) {
		if (fcntl(fd, F_GETFD) >= 0) {
			all_closed = false;
			(void)close(fd);
		} else {
			require(errno == EBADF, "could not inspect the device descriptor");
		}
	}
	std::printf("%s: run status %d, descriptor delta %+d\n",
		arguments.front(), status, after - before);
	std::fflush(stdout);
	require(all_closed && after == before,
		"a refused run retained a device descriptor");
	return status;
}

} // namespace uml::testing
