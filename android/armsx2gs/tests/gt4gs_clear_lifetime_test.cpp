// SPDX-License-Identifier: GPL-3.0+

#include "GS/GSClearLifetime.h"

#include <cstdio>

int main()
{
	GSClearLifetime<8> trace;
	using Use = decltype(trace)::Use;
	trace.Clear(0);
	trace.Clear(1);
	trace.Clear(2);
	trace.Clear(3);
	trace.Clear(4);
	trace.Resolve(0, Use::Read);
	trace.Resolve(0, Use::FullOverwrite); // Only the first use counts.
	trace.Resolve(1, Use::PartialWrite);
	trace.Resolve(2, Use::FullOverwrite);
	trace.Clear(3);
	trace.ResolveAll(Use::Unknown);
	trace.Clear(5); // Still live when the capture ends.

	const bool expected = trace.Clears() == 7 && trace.Pending() == 1 &&
		trace.Resolved(Use::Read) == 1 && trace.Resolved(Use::PartialWrite) == 1 &&
		trace.Resolved(Use::FullOverwrite) == 1 && trace.Resolved(Use::Reclear) == 1 &&
		trace.Resolved(Use::Unknown) == 2;
	if (!expected)
	{
		std::fputs("Unexpected GS clear lifetime counts\n", stderr);
		return 1;
	}
	return 0;
}
