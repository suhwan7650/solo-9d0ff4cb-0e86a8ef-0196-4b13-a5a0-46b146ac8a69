//==============================================================================
// read_line.v
//
// 线阵读行模块 / Line-array read-line controller.
// 每次读行读取 PIXELS(=8) 个像素。模块工作在“同一监测时钟”的逐拍采样域：
//   - clk        : 监测时钟，数组序列的每一个下标对应 clk 的一个上升沿（一拍）。
//   - rst        : 同步高有效复位。复位后 shift_clk / line_done 均为低，
//                  内部历史电平为 0（规格要求复位时主、备钟均低）。
//   - read_req   : 一次读行脉冲（至少一拍高）。请求当拍处于 IDLE，不产生移位；
//                  从“请求之后”的第一个主钟上升沿开始逐沿移位。
//   - main_clk   : 主钟电平序列（逐拍采样值）。
//   - backup_clk : 备钟电平序列，全程正常（高/低各 2~4 拍）。
//   - shift_clk  : 模块产生的逐拍移位时钟。每个被采用钟源的上升沿同拍拉高，
//                  高电平固定 HIGH_BEATS(=2) 拍，随后拉低；相邻脉冲低电平
//                  至少 2 拍（钟源半周期 >=2 拍且上升沿间隔 >=4 拍）。
//   - line_done  : 第 8 个移位脉冲“落下”的那一拍拉高，恰好一个拍宽，
//                  此后 shift_clk 保持低电平。
//
// 主钟停判：主钟相对上一拍无跳变的连续拍数达到 STOP_BEATS(=6) 即判停
//          （正常钟半周期最多 4 拍，单段最多 3 次相邻同值比较，不会误判）。
// 换钟策略：判停当拍建立 main_stopped/use_backup（下一拍起生效）。若仍有像素，
//          从判停之后第一个备钟上升沿起随备钟逐沿移位（该时刻早于规格允许的
//          “判停后第二个备钟上升沿”最迟起点），直到凑满 8 个脉冲。
//
// 可综合：单一 posedge clk 时序 always 块，所有寄存器在复位与各分支均有赋值，
//        不使用任何组合 always、不推断锁存器。
//==============================================================================

`timescale 1ns / 1ps

module read_line #(
  parameter integer PIXELS     = 8,  // 每行像素数
  parameter integer STOP_BEATS = 6,  // 连续无跳变拍数阈值
  parameter integer HIGH_BEATS = 2   // 移位脉冲高电平拍数（>=2）
) (
  input  wire clk,
  input  wire rst,
  input  wire read_req,
  input  wire main_clk,
  input  wire backup_clk,
  output reg  shift_clk,
  output reg  line_done
);

  // 行 FSM：IDLE -> RUN -> DONE
  localparam [1:0] L_IDLE = 2'd0;
  localparam [1:0] L_RUN  = 2'd1;
  localparam [1:0] L_DONE = 2'd2;

  // 移位脉冲发生器：IDLE(低) -> HIGH(正在输出高电平)
  localparam [1:0] P_IDLE = 2'd0;
  localparam [1:0] P_HIGH = 2'd1;

  reg [1:0] lstate;
  reg [1:0] pstate;

  reg        main_d;       // 主钟上一拍采样电平（沿检测历史）
  reg        bak_d;        // 备钟上一拍采样电平
  reg [3:0]  stall_cnt;    // 主钟连续无跳变拍计数（0..6）
  reg        main_stopped; // 主钟已判停（粘住，直到复位/新请求）
  reg        use_backup;   // 钟源选择：0=主钟，1=备钟
  reg [3:0]  pix;          // 已启动的移位脉冲数（0..8）
  reg [2:0]  hi_cnt;       // 高电平阶段剩余拍计数

  //--- 沿检测（当前采样值与上一拍历史比较）------------------------------------
  wire main_rise = main_clk  & ~main_d;
  wire main_fall = ~main_clk &  main_d;
  wire bak_rise  = backup_clk & ~bak_d;

  // 本拍是否达到“连续 6 拍无跳变”：第 6 次相邻同值比较时 stall_cnt 旧值为 5。
  wire stop_now = (lstate == L_RUN) &&
                  !main_rise && !main_fall &&
                  (stall_cnt >= STOP_BEATS - 1);

  // 只有脉冲发生器空闲时才接受新的上升沿触发；钟源半周期 >=2 拍保证不会撞车。
  wire main_trig = (lstate == L_RUN) && (pstate == P_IDLE) &&
                   main_rise && !main_stopped && !use_backup;

  wire bak_trig  = (lstate == L_RUN) && (pstate == P_IDLE) &&
                   bak_rise  && use_backup;

  wire trigger = main_trig || bak_trig;

  // 第 8 个脉冲的落下拍：P_HIGH 且 hi_cnt==1（本沿把 shift_clk 拉低），
  // 且 pix 已在第 8 个触发沿计为 8。
  wire done_pulse = (lstate == L_RUN) && (pstate == P_HIGH) &&
                    (hi_cnt == 3'd1) && (pix == PIXELS);

  //--- 单一时序块：所有状态/输出在此更新，无锁存器 -----------------------------
  always @(posedge clk) begin
    if (rst) begin
      lstate       <= L_IDLE;
      pstate       <= P_IDLE;
      main_d       <= 1'b0;
      bak_d        <= 1'b0;
      stall_cnt    <= 4'd0;
      main_stopped <= 1'b0;
      use_backup   <= 1'b0;
      pix          <= 4'd0;
      hi_cnt       <= 3'd0;
      shift_clk    <= 1'b0;
      line_done    <= 1'b0;
    end else begin
      // line_done 只由 done_pulse 驱动，天然是一拍脉冲。
      line_done <= done_pulse;

      // 沿检测历史每拍更新。
      main_d <= main_clk;
      bak_d  <= backup_clk;

      case (lstate)
        //--------------------------------------------------------------
        L_IDLE: begin
          shift_clk    <= 1'b0;
          pstate       <= P_IDLE;
          hi_cnt       <= 3'd0;
          stall_cnt    <= 4'd0;
          main_stopped <= 1'b0;
          use_backup   <= 1'b0;
          pix          <= 4'd0;
          if (read_req) begin
            // 请求当拍仍停在 IDLE（本拍即使有沿也不触发），
            // 下一拍起进入 RUN，从请求后的首个主钟上升沿开始。
            lstate <= L_RUN;
          end
        end

        //--------------------------------------------------------------
        L_RUN: begin
          // 主钟停判计数：有跳变则清零，否则累加（封顶在阈值+1）。
          if (main_rise || main_fall) begin
            stall_cnt <= 4'd0;
          end else if (stall_cnt < (STOP_BEATS + 1)) begin
            stall_cnt <= stall_cnt + 4'd1;
          end

          // 判停且仍有像素 -> 切换到备钟（寄存器下一拍生效）。
          if (stop_now && (pix < PIXELS)) begin
            main_stopped <= 1'b1;
            use_backup   <= 1'b1;
          end

          if (trigger) begin
            // 上升沿与所用钟源上升沿同拍：本沿后 shift_clk 即为高。
            shift_clk <= 1'b1;
            pstate    <= P_HIGH;
            hi_cnt    <= HIGH_BEATS;   // 高电平总拍数（含本拍之后的延续计数）
            pix       <= pix + 4'd1;
          end else if (pstate == P_HIGH) begin
            if (hi_cnt <= 3'd1) begin
              // 本拍是高电平最后一拍之后的落下拍：shift 拉低。
              shift_clk <= 1'b0;
              pstate    <= P_IDLE;
              if (pix == PIXELS) begin
                // 第 8 个脉冲落下：本拍 line_done=1（done_pulse），
                // 同时行 FSM 进入 DONE。
                lstate <= L_DONE;
              end
            end else begin
              // 继续输出高电平，递减剩余高拍数。
              shift_clk <= 1'b1;
              hi_cnt    <= hi_cnt - 3'd1;
            end
          end else begin
            // P_IDLE：移位时钟保持低，等待下一个被选钟源上升沿。
            shift_clk <= 1'b0;
          end
        end

        //--------------------------------------------------------------
        L_DONE: begin
          // 行完成后移位时钟永久保持低；line_done 已由 done_pulse 拉一拍。
          lstate    <= L_DONE;
          pstate    <= P_IDLE;
          hi_cnt    <= 3'd0;
          shift_clk <= 1'b0;
        end

        //--------------------------------------------------------------
        default: begin
          lstate       <= L_IDLE;
          pstate       <= P_IDLE;
          stall_cnt    <= 4'd0;
          main_stopped <= 1'b0;
          use_backup   <= 1'b0;
          pix          <= 4'd0;
          hi_cnt       <= 3'd0;
          shift_clk    <= 1'b0;
        end
      endcase
    end
  end
endmodule
