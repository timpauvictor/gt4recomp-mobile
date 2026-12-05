layout(set = 0, binding = 4) uniform texture2D FlareVisibility;

void ApplyGT4Flare(in vec4 fog, inout uvec4 color, inout vec4 position)
{
	uvec3 encoded = uvec3(round(fog.gba * 255.0));
	uint tag = encoded.x | (encoded.y << 8u) | (encoded.z << 16u);
	if ((tag & 0x800000u) != 0u)
	{
		ivec2 pixel = ivec2(tag & 511u, (tag >> 9u) & 7u);
		uint red = uint(round(texelFetch(FlareVisibility, pixel, 0).r * 255.0));
		color.a = (color.a * red) / 255u;
		if (red == 0u)
			position.x = 4.0 * position.w;
	}
}
