//==============================================================================
// tb_defect_uart.v
//
// 周期精确的文件驱动测试台：
//   向量文件 (+VECTORS=path) 每行一拍，6 个十进制整数：
//       <rst> <line_req> <main_clk> <backup_clk> <pixel(0..255)> <cts>
//   阈值由 plusarg 给出：+THRESHOLD=128（缺省 128）。
//   波形输出 (+OUT=path) 每行一拍，4 个整数：
//       <ready> <shift_clk> <line_done> <tx>
//   字节日志 (+BYTES=path，可选) 每行一个十进制字节，由测试台内独立的
//   2 拍/比特 UART 监视器按 tx 波形解码，顺序即实际发出顺序；仿真结束时
//   仍未收满 20 拍的残帧不写入。
//
// 对齐约定与 tb_read_line 相同：第 i 行向量在第 i 个监测上升沿之前驱动，
// DUT 在该沿采样；测试台在沿后 #1（NBA 已稳定）记录 DUT 寄存器输出，
// 输出第 i 行与输入第 i 行严格同拍。
//==============================================================================

`timescale 1ns / 1ps

module tb_defect_uart;

  reg         clk = 1'b0;
  reg         rst = 1'b1;
  reg         line_req = 1'b0;
  reg         main_clk = 1'b0;
  reg         backup_clk = 1'b0;
  reg [7:0]   pixel = 8'd0;
  reg         cts = 1'b0;
  reg [7:0]   threshold = 8'd128;

  wire        ready;
  wire        shift_clk;
  wire        line_done;
  wire        tx;

  // 监测时钟：半周期 5 时间单位，一拍 = 10 时间单位（仅仿真节拍）。
  always #5 clk = ~clk;

  defect_uart dut (
    .clk       (clk),
    .rst       (rst),
    .threshold (threshold),
    .line_req  (line_req),
    .main_clk  (main_clk),
    .backup_clk(backup_clk),
    .pixel     (pixel),
    .cts       (cts),
    .ready     (ready),
    .shift_clk (shift_clk),
    .line_done (line_done),
    .tx        (tx)
  );

  integer      vfd;
  integer      ofd;
  integer      bfd;
  integer      i;
  integer      code;
  integer      more;
  integer      v_rst;
  integer      v_req;
  integer      v_main;
  integer      v_bak;
  integer      v_pix;
  integer      v_cts;
  integer      v_thr;
  reg [1023:0] vpath;
  reg [1023:0] opath;
  reg [1023:0] bpath;

  //--- 测试台内独立 UART 解码器（逐拍状态，风格与 Python decode_uart 不同） --
  integer      dec_phase;   // 0=等待起始下降沿, 1=帧内
  integer      dec_fb;      // 帧拍号 0..19
  integer      dec_byte;
  integer      dec_bit;
  reg          prev_tx;

  initial begin
    i         = 0;
    more      = 1;
    bfd       = 0;
    dec_phase = 0;
    dec_fb    = 0;
    dec_byte  = 0;
    dec_bit   = 0;
    prev_tx   = 1'b1;

    if (!$value$plusargs("VECTORS=%s", vpath)) begin
      $display("TB_ERROR: missing +VECTORS=<path>");
      $finish(2);
    end
    if (!$value$plusargs("OUT=%s", opath)) begin
      $display("TB_ERROR: missing +OUT=<path>");
      $finish(2);
    end
    if (!$value$plusargs("BYTES=%s", bpath)) begin
      bpath = "";
    end
    if (!$value$plusargs("THRESHOLD=%d", v_thr)) begin
      v_thr = 128;
    end
    threshold = v_thr[7:0];

    vfd = $fopen(vpath, "r");
    ofd = $fopen(opath, "w");
    if (bpath != "") bfd = $fopen(bpath, "w");
    if (vfd == 0 || ofd == 0) begin
      $display("TB_ERROR: cannot open vector/output file");
      $finish(2);
    end

    while (more == 1) begin
      code = $fscanf(vfd, "%d %d %d %d %d %d",
                     v_rst, v_req, v_main, v_bak, v_pix, v_cts);
      if (code != 6) begin
        if ($feof(vfd)) begin
          more = 0;  // 正常读到文件尾
        end else begin
          $display("TB_ERROR: malformed vector line %0d (code=%0d)", i + 1, code);
          $fclose(vfd); $fclose(ofd);
          if (bfd != 0) $fclose(bfd);
          $finish(3);
        end
      end else begin
        // 本拍上升沿之前驱动向量（首行在 t=0 驱动，首个上升沿在 t=5）。
        rst        = v_rst[0];
        line_req   = v_req[0];
        main_clk   = v_main[0];
        backup_clk = v_bak[0];
        pixel      = v_pix[7:0];
        cts        = v_cts[0];

        @(posedge clk);
        #1;  // 等待非阻塞赋值更新完毕

        $fwrite(ofd, "%0d %0d %0d %0d\n", ready, shift_clk, line_done, tx);

        // ---- 独立 UART 字节监视（基于已稳定的 tx 逐拍值） ----
        // 复位拍丢弃任何在途帧并清空监视器状态（DUT 同样中止发送）。
        if (rst === 1'b1) begin
          dec_phase = 0;
          dec_fb    = 0;
          dec_byte  = 0;
        end else if (dec_phase == 0) begin
          if ((prev_tx === 1'b1) && (tx === 1'b0)) begin
            // 起始位第一拍（数组下标即本拍 i）。
            dec_phase = 1;
            dec_fb    = 0;
            dec_byte  = 0;
          end
        end else begin
          dec_fb = dec_fb + 1;
          // 数据位 k 的首拍位于帧拍 2+2k（偶数帧拍 2..16）。
          if ((dec_fb >= 2) && (dec_fb <= 16) && ((dec_fb % 2) == 0)) begin
            dec_bit = dec_fb / 2 - 1;
            if (tx === 1'b1) dec_byte = dec_byte | (1 << dec_bit);
          end
          if (dec_fb == 19) begin
            if (bfd != 0) $fwrite(bfd, "%0d\n", dec_byte);
            dec_phase = 0;
          end
        end
        prev_tx = tx;

        i = i + 1;
      end
    end

    $fclose(vfd);
    $fclose(ofd);
    if (bfd != 0) $fclose(bfd);

    #20;
    $display("TB_OK_DEFECT: %0d beats simulated, threshold=%0d", i, threshold);
    $finish(0);
  end

endmodule
