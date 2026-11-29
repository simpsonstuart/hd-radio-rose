#include <assert.h>
#include <string.h>
#include "private.h"

void frame_process(frame_t *, size_t, logical_channel_t);

void input_set_sync_state(input_t *input, unsigned int state)
{
    input->sync_state = state;
}

/* These fixtures exercise the Reed-Solomon header and sync decision only. */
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

int main(void)
{
    static input_t input;
    frame_t *frame = &input.frame;
    input.sync_state = SYNC_STATE_FINE;
    frame_init(frame, &input);
    assert(frame->rs_dec);

    memset(frame->buffer, 0xff, RS_CODEWORD_LEN);
    frame_process(frame, MAX_PDU_LEN, P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_FINE);
    assert(frame->bad_fm_headers == 1);
    frame_process(frame, MAX_PDU_LEN / 2, P3_LOGICAL_CHANNEL);
    assert(frame->bad_fm_headers == 1);

    memset(frame->buffer, 0, RS_CODEWORD_LEN);
    frame_process(frame, MAX_PDU_LEN, P1_LOGICAL_CHANNEL);
    assert(frame->bad_fm_headers == 0);

    memset(frame->buffer, 0xff, RS_CODEWORD_LEN);
    frame_process(frame, MAX_PDU_LEN, P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_FINE);
    frame_process(frame, MAX_PDU_LEN, P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_NONE);

    frame_reset(frame);
    assert(frame->bad_fm_headers == 0);
    input.sync_state = SYNC_STATE_FINE;
    frame_process(frame, P1_PDU_LEN_AM, P1_LOGICAL_CHANNEL);
    assert(input.sync_state == SYNC_STATE_NONE);
    frame_free(frame);
}
