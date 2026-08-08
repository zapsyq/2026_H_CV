from libs.PipeLine import PipeLine, ScopedTiming
from libs.AIBase import AIBase
from libs.AI2D import Ai2d
import os
import ujson
from media.media import *
from media.sensor import *
from time import *
import nncase_runtime as nn
import ulab.numpy as np
import time
import image
import random
import gc
import sys
import aidemo

#发送串口
from machine import FPIOA   # 导入FPIOA模块，使用IO口相关接口
from machine import Pin,PWM,UART # 导入Pin、PWM和UART模块，使用GPIO、PWM和串口相关接口


#按键
class KeyState:
    def __init__(self, key, debounce_ms=50):
        self.key = key
        self.last = key.value()  # 默认按键释放状态
        self.press_time = 0
        self.short_pressed = False
        self.long_pressed = False
        self.long_reported = False  # 长按已报告标志
        self.debounce_time = 0
        self.debounce_ms = debounce_ms  # 消抖时间(毫秒)

    def update(self):
        now = self.key.value()
        current_time = time.ticks_ms()
        # 消抖处理
        if time.ticks_diff(current_time, self.debounce_time) < self.debounce_ms:
            return
        # 按键按下事件 (下降沿)
        if self.last == 1 and now == 0:
            self.press_time = current_time
            self.long_reported = False  # 重置长按报告标志
            self.debounce_time = current_time
        # 按键释放事件 (上升沿)
        elif self.last == 0 and now == 1:
            press_duration = time.ticks_diff(current_time, self.press_time)
            # 短按判定 (300ms内释放)
            if press_duration < 500:
                self.short_pressed = True
            self.debounce_time = current_time
        # 按键持续按下状态
        elif self.last == 0 and now == 0:
            press_duration = time.ticks_diff(current_time, self.press_time)
            # 长按判定 (800ms后)
            if not self.long_reported and press_duration > 800:
                self.long_pressed = True
                self.long_reported = True  # 防止重复触发
        self.last = now

    def get_short_press(self):
        if self.short_pressed:
            self.short_pressed = False
            return True
        return False

    def get_long_press(self):
        if self.long_pressed:
            self.long_pressed = False
            return True
        return False

# 自定义人脸检测类，继承自AIBase基类
class FaceDetectionApp(AIBase):
    def __init__(self, kmodel_path, model_input_size, anchors, confidence_threshold=0.8, nms_threshold=0.45, rgb888p_size=[224,224], display_size=[1920,1080], debug_mode=0, roi=None):
        super().__init__(kmodel_path, model_input_size, rgb888p_size, debug_mode)  # 调用基类的构造函数

        self.class_id = [""]
        self.kmodel_path = kmodel_path  # 模型文件路径
        self.model_input_size = model_input_size  # 模型输入分辨率
        self.confidence_threshold = confidence_threshold  # 置信度阈值
        self.nms_threshold = nms_threshold  # NMS（非极大值抑制）阈值
        self.anchors = anchors  # 锚点数据，用于目标检测
        self.rgb888p_size = [ALIGN_UP(rgb888p_size[0], 16), rgb888p_size[1]]  # sensor给到AI的图像分辨率，并对宽度进行16的对齐
        self.display_size = [ALIGN_UP(display_size[0], 16), display_size[1]]  # 显示分辨率，并对宽度进行16的对齐
        self.debug_mode = debug_mode  # 是否开启调试模式
        self.ai2d = Ai2d(debug_mode)  # 实例化Ai2d，用于实现模型预处理
        self.ai2d.set_ai2d_dtype(nn.ai2d_format.NCHW_FMT, nn.ai2d_format.NCHW_FMT, np.uint8, np.uint8)  # 设置Ai2d的输入输出格式和类型

        self.uart = UART(UART.UART2, 115200)
        self.paused = False

        self.roi = roi

    # 配置预处理操作，这里使用了pad和resize，Ai2d支持crop/shift/pad/resize/affine，具体代码请打开/sdcard/app/libs/AI2D.py查看
    def config_preprocess(self, input_image_size=None):
        with ScopedTiming("set preprocess config", self.debug_mode > 0):  # 计时器，如果debug_mode大于0则开启
            ai2d_input_size = input_image_size if input_image_size else self.rgb888p_size  # 初始化ai2d预处理配置，默认为sensor给到AI的尺寸，可以通过设置input_image_size自行修改输入尺寸
            top, bottom, left, right = self.get_padding_param()  # 获取padding参数
            # 如果设置了ROI，先裁剪
            if self.roi:
                self.ai2d.crop(self.roi[0], self.roi[1], self.roi[2], self.roi[3])   # 硬件裁剪
            self.ai2d.pad([0, 0, 0, 0, top, bottom, left, right], 0, [104, 117, 123])  # 填充边缘
            self.ai2d.resize(nn.interp_method.tf_bilinear, nn.interp_mode.half_pixel)  # 缩放图像
            self.ai2d.build([1,3,ai2d_input_size[1],ai2d_input_size[0]],[1,3,self.model_input_size[1],self.model_input_size[0]])  # 构建预处理流程

    # 自定义当前任务的后处理，results是模型输出array列表
    def postprocess(self, results):
        counter = 0
        det_res = []
        with ScopedTiming("postprocess", self.debug_mode > 0):
            # 输出形状为[1, 1, 5, 2100]
            # 意思是，输出了2100个框，每个框有14个数据，其中前4个数据是xywh，后面10个是每个类别对应的置信度，这里的xy指的是中心点坐标
            for i in range(2100):
                result = results[0][0][:, i]
                max_score = max(result[4:])
                if max_score > self.confidence_threshold:
                    # 这里把位置信息恢复到1920 * 1080画布下的状态
                    x = result[0] * max(self.rgb888p_size) / max(self.model_input_size)
                    y = result[1] * max(self.rgb888p_size) / max(self.model_input_size)
                    w = result[2] * max(self.rgb888p_size) / max(self.model_input_size)
                    h = result[3] * max(self.rgb888p_size) / max(self.model_input_size)
                    det_res.append([x, y, w, h, list(result[4:]).index(max_score), max_score])
            # 这里还需要一个NMS处理，因为，套框问题比较严重，但是我这里暂时没空写这个东西了，于是简单的按照，每个类别只检测一个物体，按这个逻辑来写
            # 后续可能会把NMS也写在这里，现在暂时不写了
            det_res.sort(key=lambda x:x[-1], reverse=True)
            if len(det_res) > 0:
                return [det_res[0]]

            return []

#           #
#            det_res_single = []
#            added_class = []
#            for result in det_res:
#                if not result[-2] in added_class:
#                    added_class.append(result[-2])
#                    det_res_single.append(result)
#            return det_res_single



#            det_res.sort(key=lambda x:x[5], reverse=True)
#            det_res = det_res[:50]
#            # ---------- 以下为真正的 NMS 处理 ----------
#            # 按类别分组
#            class_groups = {}
#            for det in det_res:
#                cls = det[4]   # 类别ID在索引4
#                class_groups.setdefault(cls, []).append(det)

#            # 定义IoU计算（内部函数）
#            def iou(box1, box2):
#                # box = [x, y, w, h, class_id, score]  中心点坐标
#                x1_min = box1[0] - box1[2]/2
#                y1_min = box1[1] - box1[3]/2
#                x1_max = box1[0] + box1[2]/2
#                y1_max = box1[1] + box1[3]/2

#                x2_min = box2[0] - box2[2]/2
#                y2_min = box2[1] - box2[3]/2
#                x2_max = box2[0] + box2[2]/2
#                y2_max = box2[1] + box2[3]/2

#                inter_xmin = max(x1_min, x2_min)
#                inter_ymin = max(y1_min, y2_min)
#                inter_xmax = min(x1_max, x2_max)
#                inter_ymax = min(y1_max, y2_max)
#                inter_area = max(0, inter_xmax - inter_xmin) * max(0, inter_ymax - inter_ymin)

#                area1 = box1[2] * box1[3]
#                area2 = box2[2] * box2[3]
#                union = area1 + area2 - inter_area
#                return inter_area / union if union > 0 else 0

#            det_res_single = []    # 最终保留的框
#            for cls, dets in class_groups.items():
#                # 按置信度降序（置信度在索引5）
#                dets.sort(key=lambda d: d[5], reverse=True)
#                while dets:
#                    best = dets.pop(0)          # 当前最高分框
#                    det_res_single.append(best)
#                    # 剔除与 best 的 IoU 大于阈值的框
#                    dets = [d for d in dets if iou(best, d) < self.nms_threshold]
#            # ---------- NMS 处理结束 ----------
#            return det_res_single



    # 绘制检测结果到画面上
    def draw_result(self, pl, dets):
        with ScopedTiming("display_draw", self.debug_mode > 0):
            if dets:
                pl.osd_img.clear()  # 清除OSD图像
                for det in dets:
                    # 将检测框的坐标转换为显示分辨率下的坐标
                    x, y, w, h = map(lambda x: int(round(x, 0)), det[:4])
                    # 加上ROI偏移
                    if self.roi:
                        x += self.roi[0]
                        y += self.roi[1]
                    x = x * self.display_size[0] // self.rgb888p_size[0]
                    y = y * self.display_size[1] // self.rgb888p_size[1]
                    w = w * self.display_size[0] // self.rgb888p_size[0]
                    h = h * self.display_size[1] // self.rgb888p_size[1]
#                    pl.osd_img.draw_rectangle(x - w//2, y - h // 2, w, h, color=(255, 0, 255, 0), thickness=1)  # 绘制矩形框
                    pl.osd_img.draw_cross(x, y, color=(255,0,255,0), size=10, thickness=1)  #绘制钢球中心点
#                    pl.osd_img.draw_string_advanced(x - w//2, y - h // 2, 20, "{} {}".format(self.class_id[det[-2]], round(det[-1], 2)), color=(255, 0, 255, 0)) # 画标签和置信度
            else:
                pl.osd_img.clear()

    # 获取padding参数
    def get_padding_param(self):
        dst_w = self.model_input_size[0]  # 模型输入宽度
        dst_h = self.model_input_size[1]  # 模型输入高度
        ratio_w = dst_w / self.rgb888p_size[0]  # 宽度缩放比例
        ratio_h = dst_h / self.rgb888p_size[1]  # 高度缩放比例
        ratio = min(ratio_w, ratio_h)  # 取较小的缩放比例
        new_w = int(ratio * self.rgb888p_size[0])  # 新宽度
        new_h = int(ratio * self.rgb888p_size[1])  # 新高度
        dw = (dst_w - new_w) / 2  # 宽度差
        dh = (dst_h - new_h) / 2  # 高度差
        top = int(round(0))
        bottom = int(round(dh * 2 + 0.1))
        left = int(round(0))
        right = int(round(dw * 2 - 0.1))
        return top, bottom, left, right


if __name__ == "__main__":
    # 显示模式，默认"lcd"
    display_mode="lcd"
    display_size=[640,480]
    # 设置模型路径和其他参数
    kmodel_path = "/sdcard/yolo11n_det_320.kmodel"
    # 其它参数
    confidence_threshold = 0.7
    nms_threshold = 0.6
    anchor_len = None
    det_dim = 4
    anchors_path = None
    anchors = None
    anchors = None
    rgb888p_size = [640, 480]
    ROI = None

    # 初始化PipeLine，用于图像处理流程
    sensor = Sensor(width=640, height=480) # 构建摄像头对象
    pl = PipeLine(rgb888p_size=rgb888p_size, display_size=display_size, display_mode=display_mode)
    pl.create(sensor=sensor)  # 创建PipeLine实例
    # 初始化自定义人脸检测实例
    yolo_det = FaceDetectionApp(kmodel_path, model_input_size=[320, 320], anchors=anchors, confidence_threshold=confidence_threshold, nms_threshold=nms_threshold, rgb888p_size=rgb888p_size, display_size=display_size, debug_mode=0, roi=ROI)
    yolo_det.config_preprocess()  # 配置预处理

    #按键初始化

    fpioa = FPIOA()
    fpioa.set_function(34, FPIOA.GPIO34) #key0
    fpioa.set_function(35, FPIOA.GPIO35) #key1
    fpioa.set_function(0, FPIOA.GPIO0)   #key2
    key0 = Pin(34, Pin.IN, pull=Pin.PULL_UP, drive=7)
    key1 = Pin(35, Pin.IN, pull=Pin.PULL_UP, drive=7)
    key2 = Pin(0, Pin.IN, pull=Pin.PULL_UP, drive=7)

    keys = [key0, key1, key2]
    key_states = [KeyState(k) for k in keys]

    try:
        fps = time.clock()
        cmd = ""
        last_cmd = ""

        target_x = 0
        center_x = 0
        center_locked = False
        mode = 1
        move_state = 0  #模式二移动状态记录, 0表示在中心处, 1表示在+5处, 2表示在-5处
        five_cm = 60

        while True:
            fps.tick()
            os.exitpoint()                      # 检查是否有退出信号
            with ScopedTiming("total",0):

                # 按键检测
                for i, key_state in enumerate(key_states):
                    key_state.update()

                    if key_state.get_short_press():

                        if i == 0:
                            mode = 1


                        elif i == 1:
                            mode = 2
                            move_state = 0

                        elif i == 2:
                            center_locked = False
                            move_state = 0


                img = pl.get_frame()            # 获取当前帧数据
                res = yolo_det.run(img)         # 推理当前帧

                #串口发送数据
                if res:
                    ball = res[0]
                    ball_x = ball[0]
                    # 第一次检测到球，记录中心O点
                    if not center_locked:
                        center_x = ball_x
                        center_locked = True

                    if mode == 1:
                        target_x = center_x

                    elif mode == 2:
                        if move_state == 0:
                            target_x = center_x + five_cm
                            if abs(ball_x - target_x) <= 5:
                                move_state = 1
                        elif move_state == 1:
                            target_x = center_x - five_cm
                            if abs(ball_x - target_x) <= 5:
                                move_state = 2
                        elif move_state == 2:
                            target_x = center_x - five_cm


                    #计算偏移, 发送控制信号
                    offset = ball_x - target_x
                    if offset <= -10:
                        cmd = "R"
                    elif offset >= 10:
                        cmd = "L"
                    else:
                        cmd = "C"
                    if cmd != last_cmd:
                        print("发送:", cmd)
                        yolo_det.uart.write(cmd.encode())
                        last_cmd = cmd



                yolo_det.draw_result(pl, res)   # 绘制结果
                #显示fps
                pl.osd_img.draw_string_advanced(
                    10,
                    440,
                    30,
                    "FPS: %.2f" % fps.fps(),
                    color=(255, 255, 0, 0)
                )
                #显示当前模式
                pl.osd_img.draw_string_advanced(
                    10,
                    10,
                    30,
                    "M:%d S:%d" % (mode, move_state),
                    color=(255,255,0,0)
                )
                #画中心线做基准
                pl.osd_img.draw_line(0, 200, 640, 200, color=(255, 255, 0, 0), thickness=1)
                pl.osd_img.draw_line(0, 320, 640, 320, color=(255, 255, 0, 0), thickness=1)
                if center_locked:
                    pl.osd_img.draw_line(int(center_x), 0, int(center_x), 480, color=(255,255,0,0), thickness=1)
                pl.show_image()                 # 显示结果
                gc.collect()                    # 垃圾回收

    except Exception as e:
        print(e)                  # 打印异常信息
    finally:
        yolo_det.deinit()                       # 反初始化
        pl.destroy()                            # 销毁PipeLine实例
