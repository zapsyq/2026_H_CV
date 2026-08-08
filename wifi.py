# ============================================================
# 立创·庐山派 Lite-K230D
# K230D 自建 Wi-Fi 热点 + H.264 RTSP + VLC 播放
#
# 工作方式：
#   1. K230D 创建热点 K230D-Camera
#   2. 电脑连接 K230D-Camera
#   3. VLC -> 媒体 -> 打开网络串流
#   4. 输入 rtsp://192.168.169.1:8554/live
#
# 适用固件：
#   CanMV v1.8-0-gc2d1f5c
#   k230d_canmv_lushanpi_lite with K230D
#
# 脱机运行：保存为 /sdcard/main.py
# ============================================================

import os
import time
import network
import uctypes
import multimedia as mm

from media.sensor import *
from media.vencoder import *
from media.media import *


# ========================= 热点配置 =========================

AP_SSID = "K230D-Camera"
AP_PASSWORD = "12345678"   # 至少 8 位

# 与当前固件默认 DHCP/DNS 网段保持一致
AP_IP = "192.168.169.1"
AP_NETMASK = "255.255.255.0"
AP_GATEWAY = "192.168.169.1"
AP_DNS = "192.168.169.1"
AP_READY_WAIT_MS = 3000


# ========================= 视频配置 =========================

SENSOR_ID = 2

RTSP_PORT = 8554
RTSP_SESSION = "live"

VIDEO_WIDTH = 1280
VIDEO_HEIGHT = 720

SENSOR_INPUT_WIDTH = 1920
SENSOR_INPUT_HEIGHT = 1080
SENSOR_INPUT_FPS = 60

VIDEO_OUTPUT_FPS = 30
VIDEO_BITRATE_KBPS = 4000
VIDEO_GOP = 15

VENC_CHANNEL = VENC_CHN_ID_0
VENC_BUFFER_NUM = 4

RTSP_TIMESTAMP = 1000
STATS_PERIOD_MS = 5000


# ========================= AP 热点 =========================

def start_access_point():
    if len(AP_PASSWORD) < 8:
        raise ValueError("AP_PASSWORD 必须至少为 8 位")

    print("")
    print("========================================")
    print("[AP] 初始化 K230D 热点")
    print("========================================")

    ap = network.WLAN(network.AP_IF)

    if not ap.active():
        ap.active(True)

    print("[AP] AP 模式激活状态:", ap.active())

    # 当前 v1.8 固件不接受 channel 关键字，只配置名称和密码。
    ap.config(
        ssid=AP_SSID,
        key=AP_PASSWORD
    )

    print("[AP] 热点名称和密码配置完成")

    # 固定为当前固件默认的 192.168.169.x 网段。
    # 这样 AP、DHCP、DNS 使用同一网段。
    try:
        ap.ifconfig(
            (
                AP_IP,
                AP_NETMASK,
                AP_GATEWAY,
                AP_DNS
            )
        )
        print("[AP] AP 地址设置成功:", AP_IP)
    except BaseException as exc:
        print("[AP] 无法主动设置 AP 地址，使用固件实际地址:", repr(exc))

    print("[AP] 等待 AP 与 DHCP 服务启动...")
    time.sleep_ms(AP_READY_WAIT_MS)

    ip_info = ap.ifconfig()
    actual_ip = ip_info[0]

    if actual_ip == "0.0.0.0":
        start_ms = time.ticks_ms()

        while actual_ip == "0.0.0.0":
            os.exitpoint()

            if time.ticks_diff(time.ticks_ms(), start_ms) >= 10000:
                raise OSError("AP 热点启动超时，未获得有效 IP 地址")

            time.sleep_ms(200)
            ip_info = ap.ifconfig()
            actual_ip = ip_info[0]

    print("")
    print("========================================")
    print("[AP] K230D 热点创建成功")
    print("[AP] 热点名称:", AP_SSID)
    print("[AP] 热点密码:", AP_PASSWORD)
    print("[AP] 实际 IP 地址:", ip_info[0])
    print("[AP] 子网掩码:", ip_info[1])
    print("[AP] 网关:", ip_info[2])
    print("[AP] DNS:", ip_info[3])
    print("========================================")

    return ap, actual_ip


def get_ap_stations(ap):
    try:
        return ap.status("stations")
    except BaseException:
        return None


def get_ap_station_count(ap):
    stations = get_ap_stations(ap)

    if stations is None:
        return -1

    return len(stations)


# ========================= 摄像头信息 =========================

def print_sensor_modes():
    try:
        sensor_name, modes = Sensor.list_mode(id=SENSOR_ID)

        print("")
        print("========================================")
        print("[Sensor] 摄像头模式列表")
        print("========================================")
        print("[Sensor] 名称:", sensor_name)

        if modes:
            for index in range(len(modes)):
                mode = modes[index]
                print(
                    "[Sensor] 模式",
                    index,
                    ":",
                    mode["width"],
                    "x",
                    mode["height"],
                    "@",
                    mode["fps"],
                    "fps"
                )

        print("========================================")

    except BaseException as exc:
        print("[Sensor] 无法读取摄像头模式列表:", repr(exc))


# ========================= H.264 编码属性 =========================

def create_h264_channel_attr(encoder, width, height):
    try:
        attr = ChnAttrStr(
            encoder.PAYLOAD_TYPE_H264,
            encoder.H264_PROFILE_MAIN,
            width,
            height,
            VIDEO_BITRATE_KBPS,
            VIDEO_GOP,
            SENSOR_INPUT_FPS,
            VIDEO_OUTPUT_FPS
        )

        print("[Video] 使用扩展 ChnAttrStr 参数")
        print("[Video] 目标码率:", VIDEO_BITRATE_KBPS, "kbps")
        print("[Video] GOP:", VIDEO_GOP)
        print("[Video] 编码帧率:", SENSOR_INPUT_FPS, "->", VIDEO_OUTPUT_FPS)

        return attr

    except TypeError as exc:
        print("[Video] 扩展编码参数不受支持:", repr(exc))
        print("[Video] 使用固件默认编码参数")

        return ChnAttrStr(
            encoder.PAYLOAD_TYPE_H264,
            encoder.H264_PROFILE_MAIN,
            width,
            height
        )


# ========================= 主程序 =========================

def main():
    ap = None
    sensor = None
    encoder = None
    media_link = None
    rtsp_server = None

    media_initialized = False
    encoder_created = False
    encoder_started = False
    sensor_started = False
    rtsp_initialized = False
    rtsp_started = False
    rtsp_session_created = False

    width = ALIGN_UP(VIDEO_WIDTH, 16)
    height = VIDEO_HEIGHT

    os.exitpoint(os.EXITPOINT_ENABLE)

    try:
        # 1. 创建热点
        ap, actual_ap_ip = start_access_point()

        # 2. 摄像头模式
        print_sensor_modes()

        # 3. 摄像头
        print("")
        print("========================================")
        print("[Video] 初始化摄像头")
        print("========================================")

        sensor = Sensor(
            id=SENSOR_ID,
            width=SENSOR_INPUT_WIDTH,
            height=SENSOR_INPUT_HEIGHT,
            fps=SENSOR_INPUT_FPS
        )

        sensor.reset()

        sensor.set_framesize(
            width=width,
            height=height,
            chn=CAM_CHN_ID_0,
            alignment=12
        )

        sensor.set_pixformat(
            Sensor.YUV420SP,
            chn=CAM_CHN_ID_0
        )

        print("[Video] 摄像头编号:", SENSOR_ID)
        print(
            "[Video] 原生输入:",
            SENSOR_INPUT_WIDTH,
            "x",
            SENSOR_INPUT_HEIGHT,
            "@",
            SENSOR_INPUT_FPS,
            "fps"
        )
        print("[Video] RTSP 输出:", width, "x", height)
        print("[Video] 像素格式: YUV420SP")

        # 4. 编码器
        print("")
        print("========================================")
        print("[Video] 初始化 H.264 编码器")
        print("========================================")

        encoder = Encoder()

        # 必须在 MediaManager.init() 之前调用
        encoder.SetOutBufs(
            VENC_CHANNEL,
            VENC_BUFFER_NUM,
            width,
            height
        )

        print("[Video] VENC 缓冲区数量:", VENC_BUFFER_NUM)

        # 5. 摄像头绑定 VENC
        media_link = MediaManager.link(
            sensor.bind_info(chn=CAM_CHN_ID_0)["src"],
            (
                VIDEO_ENCODE_MOD_ID,
                VENC_DEV_ID,
                VENC_CHANNEL
            )
        )

        print("[Video] 摄像头与 VENC 绑定成功")

        MediaManager.init()
        media_initialized = True

        print("[Media] MediaManager 初始化成功")

        # 6. 创建 H.264 通道
        channel_attr = create_h264_channel_attr(
            encoder,
            width,
            height
        )

        encoder.Create(
            VENC_CHANNEL,
            channel_attr
        )

        encoder_created = True

        print("[Video] H.264 编码通道创建成功")
        print("[Video] H.264 Profile: Main")

        # 7. RTSP 服务器
        print("")
        print("========================================")
        print("[RTSP] 初始化 RTSP 服务器")
        print("========================================")

        rtsp_server = mm.rtsp_server()

        rtsp_server.rtspserver_init(RTSP_PORT)
        rtsp_initialized = True

        rtsp_server.rtspserver_createsession(
            RTSP_SESSION,
            mm.multi_media_type.media_h264,
            False
        )
        rtsp_session_created = True

        rtsp_server.rtspserver_start()
        rtsp_started = True

        print("[RTSP] RTSP 服务器启动成功")
        print("[RTSP] 端口:", RTSP_PORT)
        print("[RTSP] 会话:", RTSP_SESSION)

        # 8. 启动编码器和摄像头
        encoder.Start(VENC_CHANNEL)
        encoder_started = True
        print("[Video] H.264 编码器启动成功")

        sensor.run()
        sensor_started = True
        print("[Video] 摄像头启动成功")

        rtsp_url = "rtsp://{}:{}/{}".format(
            actual_ap_ip,
            RTSP_PORT,
            RTSP_SESSION
        )

        library_url = None
        try:
            library_url = rtsp_server.rtspserver_getrtspurl(
                RTSP_SESSION
            )
        except BaseException as exc:
            print("[RTSP] 获取库返回地址提示:", repr(exc))

        print("")
        print("================================================")
        print("K230D 热点 RTSP 推流启动成功")
        print("")
        print("电脑连接热点:")
        print("  名称:", AP_SSID)
        print("  密码:", AP_PASSWORD)
        print("")
        print("VLC 打开网络串流:")
        print(" ", rtsp_url)

        if library_url:
            print("RTSP 库返回地址:", library_url)

        print("")
        print(
            "视频参数:",
            VIDEO_WIDTH,
            "x",
            VIDEO_HEIGHT,
            VIDEO_OUTPUT_FPS,
            "FPS",
            VIDEO_BITRATE_KBPS,
            "kbps"
        )
        print("VLC 网络缓存建议: 300～500 ms")
        print("================================================")
        print("")

        # 9. 取 H.264 码流并发送
        stream_data = StreamData()

        total_frames = 0
        period_frames = 0
        period_bytes = 0
        stats_start_ms = time.ticks_ms()
        previous_station_count = -2

        while True:
            os.exitpoint()

            result = encoder.GetStream(
                VENC_CHANNEL,
                stream_data
            )

            if result not in (0, None):
                print("[Video] GetStream 异常返回:", result)
                time.sleep_ms(2)
                continue

            try:
                frame_bytes = 0

                for pack_index in range(stream_data.pack_cnt):
                    packet_size = stream_data.data_size[pack_index]

                    if packet_size <= 0:
                        continue

                    packet_data = bytes(
                        uctypes.bytearray_at(
                            stream_data.data[pack_index],
                            packet_size
                        )
                    )

                    rtsp_server.rtspserver_sendvideodata(
                        RTSP_SESSION,
                        packet_data,
                        packet_size,
                        RTSP_TIMESTAMP
                    )

                    frame_bytes += packet_size

                total_frames += 1
                period_frames += 1
                period_bytes += frame_bytes

            finally:
                encoder.ReleaseStream(
                    VENC_CHANNEL,
                    stream_data
                )

            now_ms = time.ticks_ms()
            elapsed_ms = time.ticks_diff(now_ms, stats_start_ms)

            if elapsed_ms >= STATS_PERIOD_MS:
                elapsed_s = elapsed_ms / 1000.0
                actual_fps = period_frames / elapsed_s
                bitrate_mbps = (
                    period_bytes
                    * 8.0
                    / elapsed_s
                    / 1000000.0
                )

                station_count = get_ap_station_count(ap)
                station_text = (
                    str(station_count)
                    if station_count >= 0
                    else "固件不支持查询"
                )

                print(
                    "[Stats] FPS:",
                    round(actual_fps, 1),
                    "码率:",
                    round(bitrate_mbps, 2),
                    "Mbps",
                    "连接设备:",
                    station_text,
                    "总帧数:",
                    total_frames
                )

                if (
                    station_count >= 0
                    and station_count != previous_station_count
                ):
                    print("[AP] 当前客户端:", get_ap_stations(ap))
                    previous_station_count = station_count

                period_frames = 0
                period_bytes = 0
                stats_start_ms = now_ms

    except KeyboardInterrupt as exc:
        print("[Main] 用户停止程序:", repr(exc))

    except BaseException as exc:
        error_text = repr(exc)

        if "IDE interrupt" in error_text:
            print("[Main] IDE 停止程序")
        else:
            print("")
            print("========================================")
            print("[Main] 捕获到异常")
            print("[Main] 异常类型:", type(exc))
            print("[Main] 异常内容:", error_text)
            print("========================================")

    finally:
        print("")
        print("========================================")
        print("[Stop] 开始释放资源")
        print("========================================")

        if sensor_started and sensor is not None:
            try:
                sensor.stop()
                print("[Stop] 摄像头已停止")
            except BaseException as exc:
                print("[Stop] sensor.stop 异常:", repr(exc))

        if media_link is not None:
            try:
                media_link.destroy()
                print("[Stop] 媒体绑定已解除")
            except BaseException as exc:
                print("[Stop] media_link.destroy 提示:", repr(exc))

        if encoder_started and encoder is not None:
            try:
                encoder.Stop(VENC_CHANNEL)
                print("[Stop] H.264 编码器已停止")
            except BaseException as exc:
                print("[Stop] encoder.Stop 异常:", repr(exc))

        if encoder_created and encoder is not None:
            try:
                encoder.Destroy(VENC_CHANNEL)
                print("[Stop] H.264 编码通道已销毁")
            except BaseException as exc:
                print("[Stop] encoder.Destroy 异常:", repr(exc))

        if rtsp_started and rtsp_server is not None:
            try:
                rtsp_server.rtspserver_stop()
                print("[Stop] RTSP 服务器已停止")
            except BaseException as exc:
                print("[Stop] rtspserver_stop 异常:", repr(exc))

        if rtsp_session_created and rtsp_server is not None:
            try:
                rtsp_server.rtspserver_destroysession(RTSP_SESSION)
                print("[Stop] RTSP 会话已销毁")
            except BaseException:
                pass

        if rtsp_initialized and rtsp_server is not None:
            try:
                rtsp_server.rtspserver_deinit()
                print("[Stop] RTSP 服务器已反初始化")
            except BaseException as exc:
                print("[Stop] rtspserver_deinit 异常:", repr(exc))

        if media_initialized:
            try:
                time.sleep_ms(100)
                MediaManager.deinit()
                print("[Stop] MediaManager 已释放")
            except BaseException as exc:
                print("[Stop] MediaManager.deinit 异常:", repr(exc))

        if ap is not None:
            try:
                if ap.active():
                    ap.active(False)
                print("[Stop] K230D 热点已关闭")
            except BaseException as exc:
                print("[Stop] 关闭热点异常:", repr(exc))

        os.exitpoint(os.EXITPOINT_ENABLE_SLEEP)
        time.sleep_ms(100)

        print("[Main] 程序结束")


if __name__ == "__main__":
    main()
