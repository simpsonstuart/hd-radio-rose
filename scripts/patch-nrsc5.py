"""ROSE-local reception and telemetry changes for pinned libnrsc5.

This private event is not the proposed upstream API. Keep C and Rust payloads
in sync; pointers are borrowed only for the synchronous callback duration.
"""
from pathlib import Path
import re
import sys


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise RuntimeError(f"nrsc5 changed; expected one anchor: {before[:80]}")
    return text.replace(before, after, 1)


def patch_fm_frame_control(root):
    # Backport the FM PCI matching from upstream nrsc5 PR 528
    # (326d491d702e4cbcb9af65bd7398eba1c26018fa).
    source = root / 'src/frame.c'
    text = source.read_text(encoding='utf-8')
    text = replace_once(text, '#define MAX_AUDIO_PACKETS 64', '''#define PCI_RESERVED_CW5 0x8D338D
#define PCI_RESERVED_CW6 0xD8D338
#define PCI_RESERVED_CW7 0x634CE3
#define PCI_MAX_ERRORS 4

#define MAX_AUDIO_PACKETS 64''')
    text = replace_once(text, '''            // go back to coarse sync if we fail to decode any audio packets in a P1 frame
            if ((length == MAX_PDU_LEN || length == P1_PDU_LEN_AM) && offset == 0)''', '''            // FM synchronization is checked using PCI in frame_push().
            if (length == P1_PDU_LEN_AM && offset == 0)''')
    anchor = 'void frame_push(frame_t *st, uint8_t *bits, size_t length, logical_channel_t lc)'
    text = replace_once(text, anchor, '''static int match_fm_pci(unsigned int received, unsigned int *match)
{
    static const unsigned int codewords[] = {
        PCI_AUDIO, PCI_AUDIO_OPP, PCI_AUDIO_FIXED, PCI_AUDIO_FIXED_OPP, PCI_FIXED,
        PCI_RESERVED_CW5, PCI_RESERVED_CW6, PCI_RESERVED_CW7,
    };

    for (size_t i = 0; i < sizeof(codewords) / sizeof(codewords[0]); i++)
    {
        unsigned int errors = 0;
        for (unsigned int diff = received ^ codewords[i]; diff; diff &= diff - 1)
            errors++;
        if (errors <= PCI_MAX_ERRORS)
        {
            *match = codewords[i];
            return 1;
        }
    }
    return 0;
}

''' + anchor)
    text = replace_once(text, '''    st->pci = header;
    frame_process(st, ptr - st->buffer, lc);''', '''    if (length == P1_FRAME_LEN_FM || length == P3_FRAME_LEN_MP3_MP11 || length == P3_FRAME_LEN_MP2)
    {
        if (!match_fm_pci(header, &header))
        {
            if (lc == P1_LOGICAL_CHANNEL)
                input_set_sync_state(st->input, SYNC_STATE_NONE);
            return;
        }

        // A reserved codeword is recognizable but has no supported payload.
        if (header == PCI_RESERVED_CW5 || header == PCI_RESERVED_CW6 || header == PCI_RESERVED_CW7)
            return;
    }

    st->pci = header;
    frame_process(st, ptr - st->buffer, lc);''')
    source.write_text(text, encoding='utf-8')


def patch_fm_soft_bits(text, backend):
    anchor = 'void sync_process_fm(sync_t *st)'
    text = replace_once(text, anchor,
                        (backend / 'fm_soft_bits.c').read_text(encoding='utf-8') + '\n' + anchor)
    begin = text.index('        // Calculate modulation error')
    end = text.index('        st->error_lb += error_lb;', begin)
    text = text[:begin] + '''        float weights[FFT_FM];
        const float error_lb = rose_fm_carrier_weights(st, LB_START, partitions_per_band, weights);
        const float error_ub = rose_fm_carrier_weights(st, UB_END - partitions_per_band * PARTITION_WIDTH_FM,
                                                      partitions_per_band, weights);

''' + text[end:]
    begin = text.index('        // Soft demod based on MER for each sideband')
    end = text.index('        int8_t buffer_pm[PM_BLOCK_SIZE];', begin)
    text = text[:begin] + text[end:]

    # Keep the PM, PX1 and PX2 interleaver order. Looking up the exact carrier
    # also fixes upper PX2 using the lower sideband's confidence multiplier.
    text, replacements = re.subn(
        r'(?m)^([ ]+)c = st->buffer\[([^\n\]]+)\]\[n\];\n'
        r'\1(buffer_(?:pm|px[12])\[out_\w+\+\+\]) = demod\(crealf\(c\), mult_(?:lb|ub)\);\n'
        r'\1\3 = demod\(cimagf\(c\), mult_(?:lb|ub)\);',
        r'\1const unsigned int carrier = \2;\n'
        r'\1c = st->buffer[carrier][n];\n'
        r'\1\3 = demod(crealf(c), weights[carrier]);\n'
        r'\1\3 = demod(cimagf(c), weights[carrier]);',
        text,
    )
    if replacements != 8:
        raise RuntimeError('nrsc5 changed; expected eight FM soft-decision loops')
    return text


def patch_fm_acquisition(root, backend):
    source = root / 'src/acquire.c'
    text = source.read_text(encoding='utf-8')
    anchor = 'void acquire_process(acquire_t *st)'
    text = replace_once(text, anchor,
                        (backend / 'fm_acquisition.c').read_text(encoding='utf-8') + '\n' + anchor)
    anchor = '        memset(st->sums, 0, sizeof(float complex) * st->fftcp);'
    text = replace_once(text, anchor, '''        if (st->mode == NRSC5_MODE_FM)
            rose_fm_remove_acquisition_tone(st->buffer, st->fftcp * (ACQUIRE_SYMBOLS + 1));

''' + anchor)
    source.write_text(text, encoding='utf-8')


def patch(root, backend=None):
    root = Path(root)
    backend = Path(backend or Path(__file__).resolve().parents[1] / 'backend')
    cmake = root / 'CMakeLists.txt'
    text = cmake.read_text(encoding='utf-8')
    text = replace_once(text, 'https://github.com/knik0/faad2.git',
                        'https://github.com/FreewareAdvancedAudio/faad2.git')
    # FAAD2 2.11.3 contains memory-safety fixes in the decoder.
    text = replace_once(text, 'GIT_TAG 2.11.2', 'GIT_TAG 6918ebb51b8f7e86278da15884bd7114e4b9661e')
    text = replace_once(text, 'PATCH_COMMAND patch -p1 -Ni "${CMAKE_SOURCE_DIR}/support/faad2-hdc-support.patch" || exit 0',
                        'PATCH_COMMAND git apply "${CMAKE_SOURCE_DIR}/support/faad2-hdc-support.patch"')
    text = replace_once(text, '-DBUILD_SHARED_LIBS:BOOL=OFF\n            -DCMAKE_INSTALL_PREFIX:STRING=${FAAD2_PREFIX}',
                        '-DBUILD_SHARED_LIBS:BOOL=OFF\n            -DFAAD_BUILD_CLI:BOOL=OFF\n'
                        '            -DCMAKE_INSTALL_PREFIX:STRING=${FAAD2_PREFIX}')
    cmake.write_text(text, encoding='utf-8')
    hdc = root / 'support/faad2-hdc-support.patch'
    # Only the context changed in 2.11.3. Preserve the corrected spelling.
    text = replace_once(hdc.read_text(encoding='utf-8'),
                        ' /* type definitaions */', ' /* type definitions */')
    hdc.write_text(text, encoding='utf-8', newline='\n')
    header = root / 'include/nrsc5.h'
    text = header.read_text(encoding='utf-8')
    text = replace_once(text, '        } iq;', '''        } iq;
        /* ROSE private event 0x524f5301. Interleaved I/Q, count pairs per side. */
        struct {
            unsigned int modulation; /* 4 = FM QPSK, 64 = AM primary 64-QAM */
            unsigned int count;
            const float *lower;
            const float *upper;
        } rose_constellation;''')
    header.write_text(text, encoding='utf-8')
    source = root / 'src/sync.c'
    text = source.read_text(encoding='utf-8')
    text = replace_once(text, 'void sync_process_fm(sync_t *st)',
                        (backend / 'constellation.c').read_text(encoding='utf-8') + '\nvoid sync_process_fm(sync_t *st)')
    text = replace_once(text, '        // Calculate modulation error', '''        // Already equalized; capture before soft decisions/clipping.
        if (st->bc % 4 == 0) rose_constellation_fm(st, partitions_per_band);

        // Calculate modulation error''')
    text = replace_once(text, '        decode_push_pl_pu_s_t(', '''        if (st->bc % 4 == 0) rose_constellation_am(st, primary_index);

        decode_push_pl_pu_s_t(''')
    source.write_text(patch_fm_soft_bits(text, backend), encoding='utf-8')

    patch_fm_acquisition(root, backend)
    patch_fm_frame_control(root)


if __name__ == '__main__':
    patch(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
