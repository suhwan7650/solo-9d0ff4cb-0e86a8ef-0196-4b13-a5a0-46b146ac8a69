//==============================================================================
// tb_read_line.v
//
// 周期精确的文件驱动测试台：
//   向量文件 (+VECTORS=path) 每行一拍，4 个十进制整数：
//       <rst> <read_req> <main_clk> <backup_clk>
//   输出文件 (+OUT=path) 每行一拍，2 个整数：
//       <shift_clk> <line_done>
//
// 对齐约定：第 i 行向量在第 i 个监测时钟上升沿之前驱动，DUT 在该沿采样；
// 测试台在沿后 #1（NBA 已稳定）记录 DUT 寄存器输出，因此输出第 i 行与
// 输入第 i 行严格同拍（移位上升沿与钟源上升沿下标一致）。
//==============================================================================

`timescale 1ns / 1ps

module tb_read_line;

  reg         clk = 1'b0;
  reg         rst = 1'b1;
  reg         read_req = 1'b0;
  reg         main_clk = 1'b0;
  reg         backup_clk = 1'b0;
  wire        shift_clk;
  wire        line_done;

  // 监测时钟：半周期 5 时间单位，一拍 = 10 时间单位（仅作仿真节拍，
  // 序列的每个下标对应一个上升沿）。
  always #5 clk = ~clk;

  read_line dut (
    .clk       (clk),
    .rst       (rst),
    .read_req  (read_req),
    .main_clk  (main_clk),
    .backup_clk(backup_clk),
    .shift_clk (shift_clk),
    .line_done (line_done)
  );

  integer      vfd;
  integer      ofd;
  integer      i;
  integer      code;
  integer      more;
  integer      v_rst;
  integer      v_req;
  integer      v_main;
  integer      v_bak;
  reg [1023:0] vpath;
  reg [1023:0] opath;

  initial begin
    i    = 0;
    more = 1;

    if (!$value$plusargs("VECTORS=%s", vpath)) begin
      $display("TB_ERROR: missing +VECTORS=<path>");
      $finish(2);
    end
    if (!$value$plusargs("OUT=%s", opath)) begin
      $display("TB_ERROR: missing +OUT=<path>");
      $finish(2);
    end

    vfd = $fopen(vpath, "r");
    ofd = $fopen(opath, "w");
    if (vfd == 0 || ofd == 0) begin
      $display("TB_ERROR: cannot open vector/output file");
      $finish(2);
    end

    while (more == 1) begin
      code = $fscanf(vfd, "%d %d %d %d", v_rst, v_req, v_main, v_bak);
      if (code != 4) begin
        if ($feof(vfd)) begin
          more = 0;  // 正常读到文件尾
        end else begin
          $display("TB_ERROR: malformed vector line %0d (code=%0d)", i + 1, code);
          $fclose(vfd);
          $fclose(ofd);
          $finish(3);
        end
      end else begin
        // 在本拍上升沿之前驱动向量（首行在 t=0 驱动，首个上升沿在 t=5）。
        rst        = v_rst[0];
        read_req   = v_req[0];
        main_clk   = v_main[0];
        backup_clk = v_bak[0];

        @(posedge clk);
        #1;  // 等待非阻塞赋值更新完毕

        $fwrite(ofd, "%0d %0d\n", shift_clk, line_done);
        i = i + 1;
      end
    end

    $fclose(vfd);
    $fclose(ofd);

    // 留出少量时间后结束仿真。
    #20;
    $display("TB_OK: %0d beats simulated", i);
    $finish(0);
  end

endmodule
