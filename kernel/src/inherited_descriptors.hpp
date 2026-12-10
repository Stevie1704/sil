#pragma once

namespace sil {

// Marks each descriptor above stderr close-on-exec (#431). The runner keeps
// using the descriptors that it inherits; only exec closes them, so a Process
// participant gets stdin, stdout and stderr and nothing else
// (docs/step-protocol.md). Returns false with errno set when a descriptor
// cannot be marked.
bool close_inherited_descriptors_on_exec() noexcept;

}  // namespace sil
