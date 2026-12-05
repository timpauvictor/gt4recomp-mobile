// SPDX-FileCopyrightText: 2002-2026 PCSX2 Dev Team
// SPDX-License-Identifier: GPL-3.0+

#pragma once

#include <array>
#include <bitset>
#include <cstddef>
#include <cstdint>

// Diagnostic only. A physical page can carry one pending clear. The first
// access classifies it, and an unscoped access censors all pending pages.
template <std::size_t PageCount>
class GSClearLifetime
{
public:
	enum class Use { Read, PartialWrite, FullOverwrite, Reclear, Unknown, Count };

	void Clear(std::size_t page)
	{
		Resolve(page, Use::Reclear);
		m_pending.set(page);
		++m_clears;
		++m_pending_count;
	}

	void Resolve(std::size_t page, Use use)
	{
		if (!m_pending.test(page))
			return;
		m_pending.reset(page);
		--m_pending_count;
		++m_resolved[static_cast<std::size_t>(use)];
	}

	void ResolveAll(Use use)
	{
		m_resolved[static_cast<std::size_t>(use)] += m_pending_count;
		m_pending.reset();
		m_pending_count = 0;
	}

	bool Contains(std::size_t page) const { return m_pending.test(page); }
	std::uint64_t Clears() const { return m_clears; }
	std::uint64_t Pending() const { return m_pending_count; }
	std::uint64_t Resolved(Use use) const { return m_resolved[static_cast<std::size_t>(use)]; }

private:
	std::bitset<PageCount> m_pending;
	std::array<std::uint64_t, static_cast<std::size_t>(Use::Count)> m_resolved{};
	std::uint64_t m_clears = 0;
	std::uint64_t m_pending_count = 0;
};
