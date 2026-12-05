// SPDX-License-Identifier: MIT
#pragma once

#include <cstdint>

namespace gt4::mtvu {

// These observers are used only by the opt-in Android v2.00 diagnostic.
bool flare_trial_journal_ready();
void observe_flare_reply(const std::uint8_t *data, std::uint32_t generation);
void invalidate_flare_reply(const std::uint8_t *data, std::uint32_t qwords);
void observe_flare_vu_entry(std::uint32_t pc);
void observe_flare_vu_sample(const std::uint8_t *rgba, std::uint16_t lane);

}  // namespace gt4::mtvu
