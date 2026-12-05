    if (unit == 1) {
        gt4::mtvu::observe_flare_vu_entry(pc);
        if (pc == 0x16f0 || pc == 0x16f8) {
            Unit u = unit_of(unit);
            const std::uint32_t base = u.regs->vi[2];
            std::uint16_t lane = 0;
            std::memcpy(&lane, qword(u, base + 202), sizeof(lane));
            std::uint8_t rgba[16];
            for (std::uint32_t pixel = 0; pixel < 4; ++pixel)
                for (std::uint32_t channel = 0; channel < 4; ++channel)
                    rgba[4 * pixel + channel] = qword(u, base + 203 + pixel)[4 * channel];
            gt4::mtvu::observe_flare_vu_sample(rgba, lane);
        }
    }
