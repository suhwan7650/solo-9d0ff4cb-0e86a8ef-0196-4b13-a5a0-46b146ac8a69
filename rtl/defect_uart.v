//==============================================================================
// defect_uart.v
//
// 连续扫片的亮斑上报模块 / Continuous line-scan defect-to-UART controller.
//
// 每次（并行、可流水线）接收一行 8 个像素，按阈值生成亮斑报告，并经 UART
// 发给采集卡。模块工作在与 /read-line 相同的“同一监测时钟”逐拍采样域：
// 序列下标 i = clk 的第 i 个上升沿（一拍）；TB 在沿后 #1 记录寄存器输出，
// 故输出第 i 行与输入第 i 拍严格同拍。
//
// 端口 / Ports:
//   clk          : 监测时钟。
//   rst          : 同步高有效复位（默认第 0 拍）。复位清在途行与 18 字节
//                  缓冲、恢复主钟选择（main_stopped/use_backup 清零）、
//                  shift/line_done 拉低、ready=1、tx=1（空闲）。
//   threshold[7:0]: 亮斑阈值，合法取值 1..254（协议层校验；255 保留为
//                  “整行含无效像素”标记，故阈值最大 254）。
//   line_req     : 逐拍行请求。非复位拍且本拍前的已注册 ready 为高时，
//                  同拍接受并开新行（请求当拍不产生移位，与 read_line 同）。
//   main_clk     : 主钟逐拍电平。
//   backup_clk   : 备钟逐拍电平。
//   pixel[7:0]   : 逐拍 8 位像素；仅在移位上升沿同拍被采样进当前行。
//   cts          : 逐拍 CTS。仅当发送器空闲、缓冲有字节且同拍 cts=1 时
//                  发起始位；帧内 cts 拉低不中断本帧。
//   ready        : 逐拍就绪。读行采集期间为低；且 18 字节缓冲余量不足 9
//                  字节（最坏一行报告 = 1 掩码 + 8 像素 = 9 字节）时为低。
//                  发前一行的同时只要余量够即可并行采新行。
//   shift_clk    : 沿用 read_line 的移位时钟（每脉冲高 2 拍、与所用钟源
//                  上升沿同拍）。
//   line_done    : 每行第 8 个移位脉冲落下拍拉高、恰 1 拍（连续多行各一次）。
//   tx           : UART 串行输出，空闲为 1；帧格式 0 起始、8 数据位低位
//                  在前、1 停止位，每比特固定 2 拍（整帧 20 拍）。
//
// 行报告编码（在第 8 移位脉冲落下拍原子入队）：
//   * 8 个像素中任一 == 8'hFF      -> 整行亮斑作废，只入队 1 字节 0x00；
//   * 全部像素 < threshold          -> 不产生任何字节；
//   * 否则                          -> 入队 [mask] + 按列序达标的像素，
//                                     mask 的第 k 位对应第 k 列（bit0=首列），
//                                     达标判据 pixel >= threshold。
//
// 换钟：完整沿用 read_line 的“连续 6 次无跳变判停 + 判停后首个备钟上升沿
// 起移位”时序；与单行版不同，main_stopped/use_backup 为跨行走粘滞状态——
// 主钟判停后、复位前，所有后续行都续用备钟。
//
// 可综合 / 无锁存器：仅一个 posedge clk 时序 always 块；所有输出与状态
// 寄存器在复位分支及每个状态分支（含 default）均有显式赋值；缓冲为
// 18x8 的寄存器数组（单字节/拍提交指针，行报告在完成拍一次写入至多 9 个
// 互不相同的表项）。无任何组合 always，不推断锁存器。
//==============================================================================

`timescale 1ns / 1ps

module defect_uart #(
  parameter integer PIXELS     = 8,   // 每行像素数
  parameter integer STOP_BEATS = 6,   // 主钟连续无跳变判停拍数
  parameter integer HIGH_BEATS = 2,   // 移位脉冲高电平拍数
  parameter integer BUF_DEPTH  = 18,  // 字节缓冲上限
  parameter integer MIN_FREE   = 9    // 开新行所需最小空闲字节（最坏报告长度）
) (
  input  wire        clk,
  input  wire        rst,
  input  wire [7:0]  threshold,
  input  wire        line_req,
  input  wire        main_clk,
  input  wire        backup_clk,
  input  wire [7:0]  pixel,
  input  wire        cts,
  output reg         ready,
  output reg         shift_clk,
  output reg         line_done,
  output reg         tx
);

  //---- 采集 FSM：IDLE（可握手开新行）/ RUN（8 像素移位） -------------------
  localparam [1:0] A_IDLE = 2'd0;
  localparam [1:0] A_RUN  = 2'd1;

  //---- 移位脉冲发生器 -------------------------------------------------------
  localparam [1:0] P_IDLE = 2'd0;
  localparam [1:0] P_HIGH = 2'd1;

  //---- UART 发送 FSM --------------------------------------------------------
  localparam [1:0] U_IDLE = 2'd0;
  localparam [1:0] U_SEND = 2'd1;

  reg [1:0] acq;
  reg [1:0] ps;
  reg [1:0] ustate;

  reg        main_d;       // 主钟上一拍采样（沿检测历史）
  reg        bak_d;        // 备钟上一拍采样
  reg [3:0]  stall_cnt;    // 主钟连续无跳变计数
  reg        main_stopped; // 主钟已判停（粘滞至复位）
  reg        use_backup;   // 钟源选择：0=主，1=备（粘滞至复位）
  reg [3:0]  pix;          // 已启动移位脉冲数 / 已采样像素列号 0..8
  reg [2:0]  hi_cnt;       // 高电平剩余拍计数

  reg [7:0]  cap [0:PIXELS-1];   // 本行 8 个采样像素
  reg [7:0]  mem [0:BUF_DEPTH-1];// 18 字节环形缓冲
  reg [4:0]  wr_ptr;
  reg [4:0]  rd_ptr;
  reg [5:0]  buf_cnt;             // 0..18

  reg [4:0]  bcnt;        // UART 当前行对应的帧拍号 1..19
  reg [7:0]  udata;       // 正在发送的字节

  // 块内临时量（阻塞赋值，仅在同一时钟沿的判定中使用）。
  integer    k;
  integer    qi;
  integer    qlen;
  integer    push_len;
  reg [7:0]  mask;
  reg        invalid;
  reg [1:0]  acq_nxt;

  //--- 沿检测（与 read_line 完全一致）---------------------------------------
  wire main_rise = main_clk  & ~main_d;
  wire main_fall = ~main_clk &  main_d;
  wire bak_rise  = backup_clk & ~bak_d;

  wire stop_now = (acq == A_RUN) &&
                  !main_rise && !main_fall &&
                  (stall_cnt >= STOP_BEATS - 1);

  wire main_trig = (acq == A_RUN) && (ps == P_IDLE) &&
                   main_rise && !main_stopped && !use_backup;
  wire bak_trig  = (acq == A_RUN) && (ps == P_IDLE) &&
                   bak_rise  && use_backup;
  wire trigger   = main_trig || bak_trig;

  // 第 8 脉冲落下拍：本拍 line_done=1（与 read_line 同对齐）。
  wire done_pulse = (acq == A_RUN) && (ps == P_HIGH) &&
                    (hi_cnt == 3'd1) && (pix == PIXELS);

  // UART 仅在空闲、有字节、同拍 cts=1 时发起始位。
  wire pop_now = (ustate == U_IDLE) && (buf_cnt != 6'd0) && cts;

  //--- 帧电平：帧拍 fb（0..19）-> tx 电平；比特每拍 2 拍 --------------------
  function [0:0] uart_level;
    input [4:0] fb;
    input [7:0] data;
    integer     bitidx;
    begin
      if (fb <= 5'd1) begin
        uart_level = 1'b0;                 // 起始位（两拍）
      end else if (fb >= 5'd18) begin
        uart_level = 1'b1;                 // 停止位（两拍）
      end else begin
        bitidx = fb / 5'd2 - 1;            // 数据位 0..7，低位在前
        uart_level = data[bitidx];
      end
    end
  endfunction

  //--- 单一时序块：所有状态/输出在此更新，无锁存器 -------------------------
  always @(posedge clk) begin
    if (rst) begin
      acq          <= A_IDLE;
      ps           <= P_IDLE;
      ustate       <= U_IDLE;
      main_d       <= 1'b0;
      bak_d        <= 1'b0;
      stall_cnt    <= 4'd0;
      main_stopped <= 1'b0;
      use_backup   <= 1'b0;
      pix          <= 4'd0;
      hi_cnt       <= 3'd0;
      for (k = 0; k < PIXELS; k = k + 1)
        cap[k]     <= 8'd0;
      for (k = 0; k < BUF_DEPTH; k = k + 1)
        mem[k]     <= 8'd0;
      wr_ptr       <= 5'd0;
      rd_ptr       <= 5'd0;
      buf_cnt      <= 6'd0;
      bcnt         <= 5'd0;
      udata        <= 8'd0;
      ready        <= 1'b1;   // 空缓冲、采集空闲 -> 可立即接行
      shift_clk    <= 1'b0;
      line_done    <= 1'b0;
      tx           <= 1'b1;   // UART 空闲为高
    end else begin
      // line_done 仅由 done_pulse 驱动，天然一拍脉冲（每行一次）。
      line_done <= done_pulse;

      // 沿检测历史每拍更新。
      main_d <= main_clk;
      bak_d  <= backup_clk;

      // 每拍重新初始化块内临时量。
      push_len = 0;
      acq_nxt  = acq;

      //==============================================================
      // 行采集 / 移位 FSM
      //==============================================================
      case (acq)
        //------------------------------------------------------------
        A_IDLE: begin
          shift_clk <= 1'b0;
          ps        <= P_IDLE;
          hi_cnt    <= 3'd0;
          stall_cnt <= 4'd0;
          pix       <= 4'd0;
          // 注意：main_stopped/use_backup 不在此清零——判停后跨行走备钟，
          // 仅复位恢复主钟。
          if (line_req && ready) begin
            // 请求与“本沿之前的已注册 ready”同高 -> 开新行；
            // 请求当拍仍处 IDLE 语义，首个移位沿在其后。
            acq     <= A_RUN;
            acq_nxt  = A_RUN;
          end
        end

        //------------------------------------------------------------
        A_RUN: begin
          // 主钟停判计数：有跳变清零，否则累加（封顶 STOP_BEATS+1）。
          if (main_rise || main_fall) begin
            stall_cnt <= 4'd0;
          end else if (stall_cnt < (STOP_BEATS + 1)) begin
            stall_cnt <= stall_cnt + 4'd1;
          end

          // 判停且仍有像素 -> 粘滞切换到备钟（本拍建立，下一拍起生效）。
          if (stop_now && (pix < PIXELS) && !main_stopped) begin
            main_stopped <= 1'b1;
            use_backup   <= 1'b1;
          end

          if (trigger) begin
            // 移位上升沿与钟源上升沿同拍：本沿后 shift_clk 即高；
            // 同拍采样 8 位像素到当前列 cap[pix]（pix 为旧值 0..7）。
            shift_clk <= 1'b1;
            ps        <= P_HIGH;
            hi_cnt    <= HIGH_BEATS;
            cap[pix]  <= pixel;
            pix       <= pix + 4'd1;
          end else if (ps == P_HIGH) begin
            if (hi_cnt <= 3'd1) begin
              // 高电平最后一拍之后的落下拍：shift 拉低。
              shift_clk <= 1'b0;
              ps        <= P_IDLE;
              if (pix == PIXELS) begin
                // 第 8 脉冲落下：本行完成（line_done 本拍为 1），
                // 计算报告并在同一沿原子写入环形缓冲（至多 9 字节）。
                acq     <= A_IDLE;
                acq_nxt  = A_IDLE;

                invalid = 1'b0;
                for (k = 0; k < PIXELS; k = k + 1) begin
                  if (cap[k] == 8'hFF) invalid = 1'b1;
                end

                if (invalid) begin
                  // 含 255：整行作废，只发 0x00。
                  push_len = 1;
                  mem[wr_ptr] <= 8'h00;
                end else begin
                  mask = 8'd0;
                  qlen = 0;
                  for (k = 0; k < PIXELS; k = k + 1) begin
                    if (cap[k] >= threshold) begin
                      mask[k] = 1'b1;          // bit k = 第 k 列，bit0=首列
                      qlen    = qlen + 1;
                    end
                  end
                  if (qlen == 0) begin
                    // 全低于阈值：不发字节。
                    push_len = 0;
                  end else begin
                    // 报告 = mask + 按列序达标的像素。
                    push_len = qlen + 1;
                    mem[wr_ptr] <= mask;
                    qi = 0;
                    for (k = 0; k < PIXELS; k = k + 1) begin
                      if (cap[k] >= threshold) begin
                        mem[(wr_ptr + 5'd1 + qi) % BUF_DEPTH] <= cap[k];
                        qi = qi + 1;
                      end
                    end
                  end
                end
              end
            end else begin
              // 继续输出高电平，递减剩余高拍数。
              shift_clk <= 1'b1;
              hi_cnt    <= hi_cnt - 3'd1;
            end
          end else begin
            // P_IDLE：移位保持低，等待下一个被选钟源上升沿。
            shift_clk <= 1'b0;
          end
        end

        //------------------------------------------------------------
        default: begin
          acq       <= A_IDLE;
          ps        <= P_IDLE;
          shift_clk <= 1'b0;
        end
      endcase

      //==============================================================
      // UART 发送 FSM（cts 只在发起始位的同拍采样一次）
      //==============================================================
      case (ustate)
        U_IDLE: begin
          if (pop_now) begin
            // 同拍 cts=1 且缓冲非空：取出队首字节，发起始位（帧拍 0）。
            udata  <= mem[rd_ptr];
            ustate <= U_SEND;
            bcnt   <= 5'd1;   // 下一行驱动帧拍 1
            tx     <= 1'b0;   // 起始位第一拍
          end else begin
            ustate <= U_IDLE;
            bcnt   <= 5'd0;
            tx     <= 1'b1;   // 空闲高
          end
        end

        U_SEND: begin
          // bcnt 即当前输出行对应的帧拍号（1..19），每比特两拍。
          tx <= uart_level(bcnt, udata);
          if (bcnt == 5'd19) begin
            // 停止位第二拍：本帧结束，下一拍即可发起下一帧。
            ustate <= U_IDLE;
            bcnt   <= 5'd0;
          end else begin
            bcnt <= bcnt + 5'd1;
          end
        end

        default: begin
          ustate <= U_IDLE;
          bcnt   <= 5'd0;
          tx     <= 1'b1;
        end
      endcase

      //==============================================================
      // 环形缓冲指针 / 占用计数提交（行报告写入与 UART 读出可同拍）
      //==============================================================
      if (push_len != 0) begin
        if ((wr_ptr + push_len) >= BUF_DEPTH)
          wr_ptr <= wr_ptr + push_len - BUF_DEPTH;
        else
          wr_ptr <= wr_ptr + push_len;
      end
      if (pop_now) begin
        if ((rd_ptr + 5'd1) >= BUF_DEPTH)
          rd_ptr <= 5'd0;
        else
          rd_ptr <= rd_ptr + 5'd1;
      end
      buf_cnt <= buf_cnt + push_len - (pop_now ? 1 : 0);

      //==============================================================
      // ready 寄存器：按“本沿之后”的采集状态与缓冲余量计算
      // （握手判定使用的是更新前的 ready，与逐拍波形对齐约定一致）。
      //==============================================================
      ready <= ((acq_nxt == A_IDLE) &&
                ((buf_cnt + push_len - (pop_now ? 1 : 0))
                 <= (BUF_DEPTH - MIN_FREE)));
    end
  end
endmodule
