# SPDX-License-Identifier: GPL-3.0+
# Generate an identity for the bundled shaderc compiler and its static dependencies.

cmake_minimum_required(VERSION 3.18)

file(SHA256 "${INPUT}" compiler_hash)
file(CONFIGURE OUTPUT "${OUT}" CONTENT
  "#pragma once\n#define ARMSX2_SHADER_COMPILER_ID \"sha256:@compiler_hash@\"\n"
  @ONLY)
