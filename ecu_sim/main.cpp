#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

using Clock = std::chrono::steady_clock;
using Milliseconds = std::chrono::milliseconds;
using Payload = std::vector<std::uint8_t>;

constexpr canid_t request_id = 0x7E0;
constexpr canid_t response_id = 0x7E8;
volatile std::sig_atomic_t running = 1;

void stop(int) {
    running = 0;
}

struct Options {
    std::string interface = "vcan0";
    std::string fault = "none";
    int delay_ms = 250;
    int session_timeout_ms = 1000;
    bool dtc = false;
};

int positive_integer(const std::string& text) {
    std::size_t used = 0;
    const int value = std::stoi(text, &used);
    if (used != text.size() || value <= 0) {
        throw std::runtime_error("Expected a positive integer: " + text);
    }
    return value;
}

Options parse_options(int argc, char** argv) {
    Options options;
    for (int index = 1; index < argc; ++index) {
        const std::string argument = argv[index];
        const auto next = [&]() -> std::string {
            if (++index >= argc) {
                throw std::runtime_error("Missing value after " + argument);
            }
            return argv[index];
        };
        if (argument == "--interface") {
            options.interface = next();
        } else if (argument == "--fault") {
            options.fault = next();
        } else if (argument == "--delay-ms") {
            options.delay_ms = positive_integer(next());
        } else if (argument == "--session-timeout-ms") {
            options.session_timeout_ms = positive_integer(next());
        } else if (argument == "--dtc") {
            options.dtc = true;
        } else {
            throw std::runtime_error("Unknown option: " + argument);
        }
    }
    if (options.interface.empty() || options.interface.size() >= IFNAMSIZ) {
        throw std::runtime_error("Invalid interface name");
    }
    if (options.fault != "none" && options.fault != "drop" &&
        options.fault != "delay" && options.fault != "malformed") {
        throw std::runtime_error("Fault must be none, drop, delay, or malformed");
    }
    if (options.session_timeout_ms < 50) {
        throw std::runtime_error("Session timeout must be at least 50 ms");
    }
    return options;
}

void require(bool success, const std::string& operation) {
    if (!success) {
        throw std::runtime_error(operation + ": " + std::strerror(errno));
    }
}

void send_frame(int socket_fd, const can_frame& frame) {
    const auto count = write(socket_fd, &frame, sizeof(frame));
    require(count == static_cast<ssize_t>(sizeof(frame)), "CAN write");
}

struct State {
    std::uint16_t engine_rpm = 1000;
    std::uint8_t coolant_c = 70;
    std::uint16_t battery_mv = 12500;
    std::uint8_t soc = 80;
    std::uint8_t session = 0x01;
    bool dtc = false;
    Clock::time_point last_activity = Clock::now();
};

Payload negative(std::uint8_t service, std::uint8_t nrc) {
    return {0x7F, service, nrc};
}

Payload diagnostic_response(const can_frame& frame, State& state) {
    const std::uint8_t service = frame.can_dlc >= 2 ? frame.data[1] : 0x00;
    // Only ISO-TP single frames fit here: one PCI byte plus at most seven UDS bytes.
    if (frame.can_dlc < 2 || frame.data[0] == 0 || frame.data[0] > 7 ||
        frame.data[0] + 1 > frame.can_dlc) {
        return negative(service, 0x13);
    }
    const int length = frame.data[0];
    const auto accepted = [&](Payload response) {
        state.last_activity = Clock::now();
        return response;
    };

    switch (service) {
    case 0x10:
        if (length != 2) {
            return negative(service, 0x13);
        }
        if (frame.data[2] != 0x01 && frame.data[2] != 0x03) {
            return negative(service, 0x31);
        }
        state.session = frame.data[2];
        return accepted({0x50, state.session});

    case 0x22: {
        if (length != 3) {
            return negative(service, 0x13);
        }
        // Diagnostic DIDs and numeric DID values use network (big-endian) byte order.
        const std::uint16_t did = (frame.data[2] << 8) | frame.data[3];
        Payload response = {0x62, frame.data[2], frame.data[3]};
        switch (did) {
        case 0xF100:
            response.push_back(static_cast<std::uint8_t>(state.engine_rpm >> 8));
            response.push_back(static_cast<std::uint8_t>(state.engine_rpm));
            break;
        case 0xF101:
            response.push_back(state.coolant_c);
            break;
        case 0xF102:
            response.push_back(static_cast<std::uint8_t>(state.battery_mv >> 8));
            response.push_back(static_cast<std::uint8_t>(state.battery_mv));
            break;
        case 0xF103:
            response.push_back(state.session);
            break;
        case 0xF180:
            response.insert(response.end(), {0x01, 0x00, 0x00});
            break;
        default:
            return negative(service, 0x31);
        }
        return accepted(response);
    }

    case 0x19: {
        if (length != 3) {
            return negative(service, 0x13);
        }
        if (frame.data[2] != 0x02) {
            return negative(service, 0x31);
        }
        // Availability/status 0x09 means testFailed (bit 0) and confirmedDTC (bit 3).
        Payload response = {0x59, 0x02, 0x09};
        if (state.dtc && (frame.data[3] & 0x09) != 0) {
            response.insert(response.end(), {0x12, 0x34, 0x56, 0x09});
        }
        return accepted(response);
    }

    case 0x14:
        if (length != 4) {
            return negative(service, 0x13);
        }
        if (frame.data[2] != 0xFF || frame.data[3] != 0xFF || frame.data[4] != 0xFF) {
            return negative(service, 0x31);
        }
        state.dtc = false;
        return accepted({0x54});

    case 0x3E:
        if (length != 2) {
            return negative(service, 0x13);
        }
        if (frame.data[2] != 0x00 && frame.data[2] != 0x80) {
            return negative(service, 0x31);
        }
        // Bit 7 requests no positive response, but still refreshes the S3 timer.
        return accepted(frame.data[2] == 0x80 ? Payload{} : Payload{0x7E, 0x00});

    default:
        return negative(service, 0x11);
    }
}

can_frame response_frame(const Payload& payload, bool malformed) {
    can_frame frame{};
    frame.can_id = response_id;
    frame.can_dlc = 8;
    frame.data[0] = malformed ? 8 : static_cast<std::uint8_t>(payload.size());
    std::copy(payload.begin(), payload.end(), frame.data + 1);
    return frame;
}

void broadcast_engine(int socket_fd, State& state, unsigned int tick) {
    const unsigned int phase = tick % 40;
    const unsigned int triangle = phase <= 20 ? phase : 40 - phase;
    state.engine_rpm = static_cast<std::uint16_t>(1000 + 25 * triangle);
    state.coolant_c = static_cast<std::uint8_t>(70 + (tick / 10) % 11);
    can_frame frame{};
    frame.can_id = 0x100;
    frame.can_dlc = 3;
    // DBC @1 is little-endian; the coolant signal stores Celsius plus its 40 offset.
    frame.data[0] = static_cast<std::uint8_t>(state.engine_rpm);
    frame.data[1] = static_cast<std::uint8_t>(state.engine_rpm >> 8);
    frame.data[2] = static_cast<std::uint8_t>(state.coolant_c + 40);
    send_frame(socket_fd, frame);
}

void broadcast_battery(int socket_fd, State& state, unsigned int tick) {
    state.battery_mv = static_cast<std::uint16_t>(12500 + (tick % 10) * 10);
    state.soc = static_cast<std::uint8_t>(80 - (tick / 20) % 6);
    can_frame frame{};
    frame.can_id = 0x200;
    frame.can_dlc = 3;
    frame.data[0] = static_cast<std::uint8_t>(state.battery_mv);
    frame.data[1] = static_cast<std::uint8_t>(state.battery_mv >> 8);
    frame.data[2] = state.soc;
    send_frame(socket_fd, frame);
}

struct PendingResponse {
    Clock::time_point due;
    can_frame frame;
};

void run(int socket_fd, const Options& options) {
    State state;
    state.dtc = options.dtc;
    unsigned int engine_tick = 0;
    unsigned int battery_tick = 0;
    auto next_engine = Clock::now();
    auto next_battery = next_engine;
    std::vector<PendingResponse> pending;

    while (running) {
        const auto now = Clock::now();
        if (state.session != 0x01 &&
            now - state.last_activity >= Milliseconds(options.session_timeout_ms)) {
            state.session = 0x01;
            std::cout << "Session expired; returned to default\n" << std::flush;
        }
        if (now >= next_engine) {
            broadcast_engine(socket_fd, state, engine_tick++);
            next_engine += Milliseconds(100);
            // Do not send a burst of stale cyclic frames after a scheduling stall.
            if (next_engine <= now) {
                next_engine = now + Milliseconds(100);
            }
        }
        if (now >= next_battery) {
            broadcast_battery(socket_fd, state, battery_tick++);
            next_battery += Milliseconds(500);
            if (next_battery <= now) {
                next_battery = now + Milliseconds(500);
            }
        }
        for (auto item = pending.begin(); item != pending.end();) {
            if (item->due <= now) {
                send_frame(socket_fd, item->frame);
                item = pending.erase(item);
            } else {
                ++item;
            }
        }

        pollfd descriptor{socket_fd, POLLIN, 0};
        const int ready = poll(&descriptor, 1, 10);
        if (ready < 0 && errno == EINTR) {
            continue;
        }
        require(ready >= 0, "CAN poll");
        if (descriptor.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            throw std::runtime_error("CAN socket became unavailable");
        }
        if (!(descriptor.revents & POLLIN)) {
            continue;
        }

        can_frame request{};
        const auto count = read(socket_fd, &request, sizeof(request));
        if (count < 0 && (errno == EAGAIN || errno == EINTR)) {
            continue;
        }
        require(count == static_cast<ssize_t>(sizeof(request)), "CAN read");
        if (request.can_id != request_id) {
            continue;
        }
        const auto response = diagnostic_response(request, state);
        if (response.empty() || options.fault == "drop") {
            continue;
        }
        const auto frame = response_frame(response, options.fault == "malformed");
        if (options.fault == "delay") {
            pending.push_back({Clock::now() + Milliseconds(options.delay_ms), frame});
        } else {
            send_frame(socket_fd, frame);
        }
    }
}

void print_usage() {
    std::cout << "ecu_sim [--interface vcan0] [--dtc]\n"
                 "        [--fault none|drop|delay|malformed] [--delay-ms 250]\n"
                 "        [--session-timeout-ms 1000]\n";
}

int main(int argc, char** argv) {
    for (int index = 1; index < argc; ++index) {
        if (std::string(argv[index]) == "--help") {
            print_usage();
            return 0;
        }
    }
    int socket_fd = -1;
    try {
        const auto options = parse_options(argc, argv);
        std::signal(SIGINT, stop);
        std::signal(SIGTERM, stop);
        socket_fd = socket(PF_CAN, SOCK_RAW | SOCK_NONBLOCK, CAN_RAW);
        require(socket_fd >= 0, "Create SocketCAN socket");

        ifreq interface{};
        std::copy(options.interface.begin(), options.interface.end(), interface.ifr_name);
        require(ioctl(socket_fd, SIOCGIFINDEX, &interface) == 0, "Find CAN interface");

        // Include format flags in the filter so remote/extended frames cannot look like requests.
        can_filter filter{};
        filter.can_id = request_id;
        filter.can_mask = CAN_SFF_MASK | CAN_EFF_FLAG | CAN_RTR_FLAG | CAN_ERR_FLAG;
        require(setsockopt(socket_fd, SOL_CAN_RAW, CAN_RAW_FILTER, &filter, sizeof(filter)) == 0,
                "Set CAN request filter");

        sockaddr_can address{};
        address.can_family = AF_CAN;
        address.can_ifindex = interface.ifr_ifindex;
        require(bind(socket_fd, reinterpret_cast<sockaddr*>(&address), sizeof(address)) == 0,
                "Bind CAN interface");
        std::cout << "ECU ready on " << options.interface << '\n' << std::flush;
        run(socket_fd, options);
        close(socket_fd);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "ecu_sim: " << error.what() << '\n';
        if (socket_fd >= 0) {
            close(socket_fd);
        }
        return 1;
    }
}
