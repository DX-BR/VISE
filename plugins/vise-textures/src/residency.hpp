#pragma once

#include <cstddef>
#include <cstdint>
#include <span>
#include <string_view>

namespace vise_textures {

// Internal key range used at 1.0.2.1 RVA 0x4FCECB7. The game copies the
// keys synchronously and returns a reference-counted 32-bit set handle.
struct TextureKeys {
    const std::uint64_t* data;
    std::uint32_t count;
};
static_assert(offsetof(TextureKeys, count) == 8);

struct TextureSetApi {
    const void* (*find)(std::uint64_t);
    void (*request)(std::uint32_t*, const TextureKeys*, std::uint8_t, std::uint8_t, std::uint8_t);
    bool (*loaded)(std::uint32_t);
    void (*release)(std::uint32_t*);
};

// First bytes of a game function: a hex string with `??` for bytes that may
// differ, such as code a runner rewrites when it maps the game image.
[[nodiscard]] inline bool code_matches(std::span<const std::uint8_t> code, std::string_view pattern) {
    const auto digit = [](char c) { return c <= '9' ? c - '0' : c - 'A' + 10; };
    if (pattern.size() + 1 != code.size() * 3) {
        return false;
    }
    for (std::size_t i = 0; i < code.size(); ++i) {
        const char* two = pattern.data() + i * 3;
        if (two[0] != '?' && code[i] != digit(two[0]) * 16 + digit(two[1])) {
            return false;
        }
    }
    return true;
}

struct BaseMipSet {
    // The game makes a stack copy and packs the count into 14 bits.
    static constexpr std::size_t max_keys = 256;
    static constexpr std::uint32_t invalid = 0x80000000u;
    std::span<const std::uint64_t> keys;
    std::uint32_t handle = invalid;
    bool resident = false;

    bool requested() const { return (handle & 0x1FFFFFFFu) != 0; }

    void update(const TextureSetApi& api) {
        if (resident || keys.empty()) {
            return;
        }
        if (requested()) {
            resident = api.loaded(handle);
            return;
        }
        // Enqueueing the keys precedes publication of the index. An early
        // lookup by the set builder would bind the game's fallback instead.
        for (const auto key : keys) {
            if (!api.find(key)) {
                return;
            }
        }
        // Tier zero owns the base group, including a one-mip texture.
        // Higher tiers can still be requested and dropped by the drawable.
        const TextureKeys range{keys.data(), static_cast<std::uint32_t>(keys.size())};
        api.request(&handle, &range, 0, 0, 0);
    }

    void release(const TextureSetApi& api) {
        if (requested()) {
            api.release(&handle);
            handle = invalid;
            resident = false;
        }
    }
};

}  // namespace vise_textures
