#include <assert.h>
#include <string.h>
#include "private.h"

void input_set_sync_state(input_t *input, unsigned int state)
{
    input->sync_state = state;
}

/* These fixtures exercise frame-control matching and the sync decision. */
void output_align(output_t *output, unsigned int program, unsigned int stream, unsigned int offset)
{
    (void)output; (void)program; (void)stream; (void)offset;
    assert(0);
}

void output_push(output_t *output, const packet_ref_t *packet)
{
    (void)output; (void)packet;
    assert(0);
}

void output_aas_push(output_t *output, uint8_t *data, unsigned int length)
{
    (void)output; (void)data; (void)length;
    assert(0);
}

void nrsc5_report_audio_service(nrsc5_t *radio, unsigned int program, unsigned int access,
                                unsigned int type, unsigned int codec, unsigned int blend,
                                int gain, unsigned int delay, unsigned int latency)
{
    (void)radio; (void)program; (void)access; (void)type; (void)codec;
    (void)blend; (void)gain; (void)delay; (void)latency;
    assert(0);
}

static void set_pci(uint8_t *bits, unsigned int start, unsigned int step,
                    unsigned int width, unsigned int pci)
{
    for (unsigned int i = 0; i < width; i++)
        bits[(start + i * step) ^ 7] = (pci >> (23 - i)) & 1;
}

int main(void)
{
    const unsigned int audio_pci = 0x38D8D3;
    static uint8_t fm_p1[P1_FRAME_LEN_FM], fm_p3[P3_FRAME_LEN_MP3_MP11];
    static uint8_t am_p1[P1_FRAME_LEN_AM];
    static input_t input;
    frame_t *frame = &input.frame;
    input.sync_state = SYNC_STATE_FINE;
    frame_init(frame, &input);
    assert(frame->rs_dec);

    // All-one payload bits yield an unrepairable Reed-Solomon audio header.
    memset(fm_p1, 1, sizeof(fm_p1));
    set_pci(fm_p1, P1_FRAME_LEN_FM - 30000, 1248, 24, audio_pci);
    frame_push(frame, fm_p1, sizeof(fm_p1), P1_LOGICAL_CHANNEL);
    frame_push(frame, fm_p1, sizeof(fm_p1), P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_FINE);
    assert(frame->pci == audio_pci);

    // Four flipped PCI bits are corrected before dispatching the payload.
    set_pci(fm_p1, P1_FRAME_LEN_FM - 30000, 1248, 24, audio_pci ^ 0xF);
    frame->pci = 0;
    frame_push(frame, fm_p1, sizeof(fm_p1), P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_FINE);
    assert(frame->pci == audio_pci);

    // An unsupported but recognizable codeword does not lose sync.
    set_pci(fm_p1, P1_FRAME_LEN_FM - 30000, 1248, 24, 0x8D338D);
    frame_push(frame, fm_p1, sizeof(fm_p1), P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_FINE);
    assert(frame->pci == audio_pci);

    // Invalid P3 control bits discard that frame. Invalid P1 control bits
    // send the decoder back to acquisition.
    frame_push(frame, fm_p3, sizeof(fm_p3), P3_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_FINE);
    assert(frame->pci == audio_pci);
    set_pci(fm_p1, P1_FRAME_LEN_FM - 30000, 1248, 24, audio_pci ^ 0x1F);
    frame_push(frame, fm_p1, sizeof(fm_p1), P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_NONE);

    frame_reset(frame);
    input.sync_state = SYNC_STATE_FINE;
    memset(am_p1, 1, sizeof(am_p1));
    set_pci(am_p1, 120, 160, 22, audio_pci);
    frame_push(frame, am_p1, sizeof(am_p1), P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_NONE);
    frame_free(frame);
}
