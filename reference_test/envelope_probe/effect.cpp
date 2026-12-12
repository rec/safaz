#include "Effects.h"
#include "Opcode.h"

#include <array>
#include <fstream>
#include <iostream>
#include <string_view>
#include <vector>

int main(int argc, char** argv)
{
    if (argc < 4) {
        std::cerr << "usage: effect_probe input.f32 output.f32 type=effect [opcode=value ...]\n";
        return 1;
    }

    std::vector<sfz::Opcode> members;
    for (int i = 3; i < argc; ++i) {
        const std::string_view setting(argv[i]);
        const auto equals = setting.find('=');
        if (equals == 0 || equals == std::string_view::npos)
            return 1;
        members.emplace_back(setting.substr(0, equals), setting.substr(equals + 1));
    }
    sfz::EffectFactory factory;
    factory.registerStandardEffectTypes();
    auto effect = factory.makeEffect(members);
    std::ifstream input(argv[1], std::ios::binary);
    std::ofstream output(argv[2], std::ios::binary);
    if (!input || !output || !effect)
        return 1;

    constexpr int block = 256;
    effect->setSampleRate(48000);
    effect->setSamplesPerBlock(block);
    std::array<std::array<float, block>, 2> in {}, out {};
    std::array<float, 2 * block> interleaved {};
    const float* inChannels[] = { in[0].data(), in[1].data() };
    float* outChannels[] = { out[0].data(), out[1].data() };
    for (;;) {
        input.read(reinterpret_cast<char*>(interleaved.data()), sizeof(interleaved));
        const auto bytes = input.gcount();
        if (bytes == 0)
            break;
        if (bytes % (2 * sizeof(float)))
            return 1;
        const auto frames = static_cast<unsigned>(bytes / (2 * sizeof(float)));
        for (unsigned frame = 0; frame < frames; ++frame) {
            in[0][frame] = interleaved[2 * frame];
            in[1][frame] = interleaved[2 * frame + 1];
        }
        effect->process(inChannels, outChannels, frames);
        for (unsigned frame = 0; frame < frames; ++frame) {
            interleaved[2 * frame] = out[0][frame];
            interleaved[2 * frame + 1] = out[1][frame];
        }
        output.write(reinterpret_cast<const char*>(interleaved.data()), bytes);
    }
    output.close();
    return input.eof() && output ? 0 : 1;
}
