#pragma once

namespace sil {

// Opens /dev/null onto each closed descriptor 0, 1 and 2. Without this, the
// next file or pipe that the runner opens takes that number, and the runner's
// own stdout and stderr output goes into it, for example into the Recording.
// Returns false with errno set when /dev/null cannot be opened.
bool open_closed_standard_descriptors() noexcept;

// Marks each descriptor above stderr close-on-exec (#431). The runner keeps
// using the descriptors that it inherits; only exec closes them, so a Process
// participant gets stdin, stdout and stderr and nothing else
// (docs/step-protocol.md). Returns false with errno set when a descriptor
// cannot be marked.
bool close_inherited_descriptors_on_exec() noexcept;

}  // namespace sil
