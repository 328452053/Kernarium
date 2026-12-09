// SPDX-License-Identifier: GPL-2.0-or-later

#import <XCTest/XCTest.h>

#include "../../GuestHost/Sources/ConsoleOutputRelay.hpp"

#include <atomic>

namespace {

using guesthost::ConsoleOutputRelay;
constexpr NSUInteger cap = 128 * 1024;

// Count submissions as well as calls: an empty drain per chunk would be
// invisible to the receiver but still leave unbounded main-queue work.
struct Harness final {
    std::atomic<NSUInteger> enqueued {};
    std::unique_ptr<ConsoleOutputRelay> relay;

    static std::shared_ptr<Harness> make()
    {
        auto harness = std::make_shared<Harness>();
        auto weak = std::weak_ptr(harness);
        harness->relay = std::make_unique<ConsoleOutputRelay>(^(dispatch_block_t drain) {
            if (auto owner = weak.lock()) {
                ++owner->enqueued;
                dispatch_async(dispatch_get_main_queue(), ^{
                    (void)owner; // The queue must not outlive its relay.
                    drain();
                });
            }
        });
        return harness;
    }

    void send(NSData* data) { relay->forward(data.bytes, data.length); }
};

bool await(dispatch_semaphore_t semaphore)
{
    return dispatch_semaphore_wait(semaphore,
        dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)) == 0;
}

bool onConsole(dispatch_block_t work)
{
    auto done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
        work();
        dispatch_semaphore_signal(done);
    });
    return await(done);
}

void mainBarrier(XCTestCase* self)
{
    auto* passed = [[XCTestExpectation alloc] initWithDescription:@"Main queue barrier"];
    dispatch_async(dispatch_get_main_queue(), ^{ [passed fulfill]; });
    XCTAssertEqual([XCTWaiter waitForExpectations:@[passed] timeout:5], XCTWaiterResultCompleted);
    (void)self;
}

NSData* pattern(NSUInteger length)
{
    auto* result = [NSMutableData dataWithLength:length];
    auto* bytes = static_cast<unsigned char*>(result.mutableBytes);
    for (NSUInteger index = 0; index < length; ++index)
        bytes[index] = ((index >> 8) ^ index) & 255;
    return result;
}

} // namespace

@interface ConsoleOutputRelayTests : XCTestCase
@end

@implementation ConsoleOutputRelayTests

- (void)testFloodQueuesOneDrainKeepsPrefixCountsLossAndTapsEveryByte
{
    auto host = Harness::make();
    NSData* sent = pattern(4 * cap + 17);
    NSMutableData* observed = [NSMutableData data];
    __block uint64_t seenEpoch = 0;
    auto* deliveries = [NSMutableArray<NSData*> array];
    __block uint64_t dropped = 0;
    host->relay->replace(nil, ^(const void* bytes, size_t length, uint64_t epoch) {
        XCTAssertFalse(NSThread.isMainThread);
        [observed appendBytes:bytes length:length];
        seenEpoch = epoch;
    }, ^(NSData* data, uint64_t lost, uint64_t epoch) {
        XCTAssertTrue(NSThread.isMainThread);
        XCTAssertEqual(epoch, seenEpoch);
        [deliveries addObject:data];
        dropped = lost;
    });
    XCTAssertTrue(onConsole(^{
        const auto* bytes = static_cast<const char*>(sent.bytes);
        for (NSUInteger offset = 0; offset < sent.length; offset += 997)
            host->relay->forward(bytes + offset, std::min<NSUInteger>(997, sent.length - offset));
    }));
    XCTAssertEqual(host->enqueued.load(), 1U);
    XCTAssertEqual(deliveries.count, 0U);
    mainBarrier(self);
    XCTAssertEqualObjects(observed, sent);
    XCTAssertEqualObjects(deliveries, (@[[sent subdataWithRange:NSMakeRange(0, cap)]]));
    XCTAssertEqual(dropped, sent.length - cap);

    // Replay an ordinary boot's volume after overflowing the previous batch.
    NSData* ordinary = pattern(32199);
    XCTAssertTrue(onConsole(^{
        for (NSUInteger offset = 0; offset < ordinary.length; offset += 4096)
            host->relay->forward(static_cast<const char*>(ordinary.bytes) + offset,
                std::min<NSUInteger>(4096, ordinary.length - offset));
    }));
    mainBarrier(self);
    XCTAssertEqual(host->enqueued.load(), 2U);
    XCTAssertEqual(deliveries.count, 2U);
    XCTAssertEqualObjects(deliveries.lastObject, ordinary);
    XCTAssertEqual(dropped, 0U);
}

- (void)testReplacementClearsPendingBoundedBytesButLegacyCallsSurviveSwitches
{
    auto host = Harness::make();
    NSData* old = pattern(cap + 41);
    NSData* fresh = pattern(50);
    NSMutableArray<NSData*>* legacy = [NSMutableArray array];
    NSMutableArray<NSData*>* bounded = [NSMutableArray array];
    host->relay->replace(nil, nil, ^(NSData*, uint64_t, uint64_t) {
        XCTFail(@"Retired bounded handler was called");
    });
    XCTAssertTrue(onConsole(^{ host->send(old); }));
    host->relay->replace(nil, nil, ^(NSData* data, uint64_t lost, uint64_t) {
        XCTAssertEqual(lost, 0U);
        [bounded addObject:data];
    });
    XCTAssertTrue(onConsole(^{ host->send(fresh); }));
    XCTAssertEqual(host->enqueued.load(), 1U);
    mainBarrier(self);
    XCTAssertEqualObjects(bounded, (@[fresh]));

    XCTAssertTrue(onConsole(^{ host->send(old); }));
    host->relay->replace(nil); // Clear bounded output with a drain pending.
    mainBarrier(self);
    XCTAssertEqualObjects(bounded, (@[fresh]));

    // Switch both directions without making the already queued legacy blocks
    // share a drain, change owner, or acquire the bounded byte limit.
    host->relay->replace(nil, nil, ^(NSData*, uint64_t, uint64_t) {
        XCTFail(@"Bounded output survived switching to legacy");
    });
    XCTAssertTrue(onConsole(^{ host->send(fresh); }));
    host->relay->replace(^(NSData* data) { [legacy addObject:data]; });
    XCTAssertTrue(onConsole(^{ host->send(old); host->send(fresh); }));
    host->relay->replace(nil, nil, ^(NSData* data, uint64_t, uint64_t) {
        [bounded addObject:data];
    });
    XCTAssertTrue(onConsole(^{ host->send(fresh); }));
    mainBarrier(self);
    XCTAssertEqualObjects(legacy, (@[old, fresh]));
    XCTAssertEqualObjects(bounded, (@[fresh, fresh]));

    host->relay->replace(^(NSData* data) { [legacy addObject:data]; });
    XCTAssertTrue(onConsole(^{ host->send(old); }));
    host->relay->replace(nil);
    mainBarrier(self);
    XCTAssertEqualObjects(legacy, (@[old, fresh, old]));
}

- (void)testPendingBoundedDrainDoesNotKeepAClearedConsumerAlive
{
    auto host = Harness::make();
    __weak NSObject* weakTarget;
    {
        NSObject* target = [NSObject new];
        weakTarget = target;
        host->relay->replace(nil, nil, ^(NSData*, uint64_t, uint64_t) {
            XCTAssertNotNil(target);
            XCTFail(@"Cleared consumer was called");
        });
        XCTAssertTrue(onConsole(^{ host->send(pattern(61)); }));
    }
    XCTAssertNotNil(weakTarget);
    host->relay->replace(nil);
    XCTAssertNil(weakTarget);
    mainBarrier(self);
}

- (void)testBoundaryBeforeADrainDiscardsItsBytesAndLoss
{
    auto host = Harness::make();
    NSData* old = pattern(cap + 41);
    NSData* fresh = pattern(51);
    NSMutableArray<NSNumber*>* tapEpochs = [NSMutableArray array];
    NSMutableArray<NSNumber*>* drainEpochs = [NSMutableArray array];
    host->relay->replace(nil, ^(const void*, size_t, uint64_t epoch) {
        [tapEpochs addObject:@(epoch)];
    }, ^(NSData* data, uint64_t lost, uint64_t epoch) {
        XCTAssertEqualObjects(data, fresh);
        XCTAssertEqual(lost, 0U);
        [drainEpochs addObject:@(epoch)];
    });
    XCTAssertTrue(onConsole(^{ host->send(old); }));
    host->relay->markBoundary();
    XCTAssertTrue(onConsole(^{ host->send(fresh); }));
    XCTAssertEqual(host->enqueued.load(), 1U);
    mainBarrier(self);
    XCTAssertEqual(tapEpochs.count, 2U);
    XCTAssertNotEqualObjects(tapEpochs.firstObject, tapEpochs.lastObject);
    XCTAssertEqual(drainEpochs.count, 1U);
    XCTAssertEqualObjects(drainEpochs.firstObject, tapEpochs.lastObject);
}

- (void)testBoundaryFromAnActiveDrainDeliversNewEpochInANewDrain
{
    auto host = Harness::make();
    auto weak = std::weak_ptr(host);
    NSData* old = pattern(19);
    NSData* fresh = pattern(73);
    auto* finished = [[XCTestExpectation alloc] initWithDescription:@"new drain"];
    __block uint64_t prior = 0;
    host->relay->replace(nil, nil, ^(NSData* data, uint64_t lost, uint64_t epoch) {
        XCTAssertEqual(lost, 0U);
        if ([data isEqual:old]) {
            if (auto owner = weak.lock()) {
                prior = epoch;
                owner->relay->markBoundary();
                XCTAssertTrue(onConsole(^{ owner->send(fresh); }));
                XCTAssertEqual(owner->enqueued.load(), 2U);
            }
        } else {
            XCTAssertEqualObjects(data, fresh);
            XCTAssertGreaterThan(epoch, prior);
            [finished fulfill];
        }
    });
    XCTAssertTrue(onConsole(^{ host->send(old); }));
    XCTAssertEqual([XCTWaiter waitForExpectations:@[finished] timeout:5], XCTWaiterResultCompleted);
}

- (void)testInFlightTapCannotAppendAcrossBoundaryOrClear
{
    for (bool clear : {false, true}) {
        auto host = Harness::make();
        NSData* old = pattern(71);
        NSData* fresh = pattern(57);
        auto entered = dispatch_semaphore_create(0);
        auto resume = dispatch_semaphore_create(0);
        auto done = dispatch_semaphore_create(0);
        auto* deliveries = [NSMutableArray<NSData*> array];
        KernariumBoundedConsoleOutputHandler drain = ^(NSData* data, uint64_t, uint64_t) {
            [deliveries addObject:data];
        };
        host->relay->replace(nil, ^(const void*, size_t length, uint64_t) {
            if (length == old.length) {
                dispatch_semaphore_signal(entered);
                XCTAssertTrue(await(resume));
            }
        }, drain);
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
            host->send(old);
            dispatch_semaphore_signal(done);
        });
        XCTAssertTrue(await(entered));
        if (clear) {
            host->relay->replace(nil);
            host->relay->replace(nil, nil, drain);
        } else {
            host->relay->markBoundary();
        }
        dispatch_semaphore_signal(resume);
        XCTAssertTrue(await(done));
        XCTAssertTrue(onConsole(^{ host->send(fresh); }));
        mainBarrier(self);
        XCTAssertEqualObjects(deliveries, (@[fresh]));
    }
}

@end
