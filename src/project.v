/*
 * 12x8 Ring Oscillator TRNG - raw bit sampler
 * 96 independent 15-inversion ring oscillators (14 INV + 1 NAND).
 * One D flip-flop per oscillator, eight selected outputs, no XOR.
 *
 * TEST_MODE injects a known 8-bit pattern into the 96 sampling flip-flops,
 * without running any ring. It verifies the sampling and readout logic,
 * but does not demonstrate physical entropy or RO oscillation.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
`default_nettype none

// Functional SKY130 cell models for RTL testing ONLY. During physical
// synthesis and GL_TEST the real SKY130 standard-cell models are used.
`ifdef RTL_TEST
module sky130_fd_sc_hd__inv_2 (input wire A, output wire Y);
    assign Y = ~A;
endmodule
module sky130_fd_sc_hd__nand2_1 (
    input wire A, input wire B, output wire Y
);
    assign Y = ~(A & B);
endmodule
`endif

(* keep_hierarchy = "yes" *)
module ro_trng_ring15 (
    input  wire en,
    output wire osc
);
    // NAND + 14 inverters = 15 inverting stages in a closed loop.
    (* keep = "true" *) wire [14:0] node;
    (* keep = "true", dont_touch = "true" *)
    sky130_fd_sc_hd__nand2_1 u_nand (
        .A(node[14]), .B(en), .Y(node[0])
    );
    genvar j;
    generate
        for (j = 0; j < 14; j = j + 1) begin : g_inv
            (* keep = "true", dont_touch = "true" *)
            sky130_fd_sc_hd__inv_2 u_inv (
                .A(node[j]), .Y(node[j+1])
            );
        end
    endgenerate

    // node[1] is held at 0 when en=0 (node[0] is held at 1).
    // Sampling this node makes inactive rings produce a known zero.
    assign osc = node[1];
endmodule

module tt_um_tmartins_ro_trng_12x8 (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
    // ui_in[2:0]: group low 3 bits; ui_in[5]: group high bit (0..11)
    // ui_in[3]:   RUN, allows the selected ROs to oscillate
    // ui_in[4]:   TEST_MODE; 1=sample uio_in[7:0] instead of real ROs
    // ui_in[7:6]: unused
    // clk:        sampling clock, every rising edge produces a new sample
    // uo_out[7:0]: eight raw bits from the selected group's eight DFFs
    // uio_in[7:0]: test pattern, used ONLY when TEST_MODE=1
    // uio_out and uio_oe: all zero, no bidirectional output drivers

    wire [3:0] group_sel = {ui_in[5], ui_in[2:0]};
    wire run_enable = ena && rst_n && ui_in[3];
    wire test_mode  = ui_in[4];
    wire ring_enable = run_enable && !test_mode;

    (* keep = "true" *) wire [95:0] sampled_bits;
    genvar i;
    generate
        for (i = 0; i < 96; i = i + 1) begin : g_ro
            localparam [3:0] GROUP = (i / 8);
            localparam integer LANE = (i % 8);
            wire selected = (group_sel == GROUP);
            wire en_local = ring_enable && selected;
            (* keep = "true" *) wire ro_signal;

            (* keep = "true", dont_touch = "true" *)
            ro_trng_ring15 u_ring (
                .en(en_local), .osc(ro_signal)
            );

            // The test input only exists for digital verification.
            // Non-selected groups sample zero in TEST_MODE.
            wire d_input = test_mode
                ? (selected ? uio_in[LANE] : 1'b0)
                : ro_signal;

            // One DFF per RO. All 96 DFFs use the external sampling clock.
            // There is no XOR, counter or autonomous pseudo-random logic.
            (* keep = "true" *) reg sample_q;
            always @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    sample_q <= 1'b0;
                else if (!run_enable)
                    sample_q <= 1'b0;
                else
                    sample_q <= d_input;
            end
            assign sampled_bits[i] = sample_q;
        end
    endgenerate

    // Eight 12:1 multiplexers, selecting groups 0 through 11.
    // Code points 12..15 select no group and must return zero, not X or
    // an out-of-range part-select. MUXes are AFTER all sampling DFFs.
    assign uo_out = (group_sel < 4'd12)
                  ? sampled_bits[{group_sel, 3'b000} +: 8]
                  : 8'b00000000;
    assign uio_out = 8'b00000000;
    assign uio_oe  = 8'b00000000;

    wire _unused = &{ui_in[7:6], 1'b0};
endmodule
`default_nettype wire
