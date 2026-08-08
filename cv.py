import os
from media.media import *
from media.sensor import *
from media.display import *
from time import *
import time
import image
import gc

#发送串口
from machine import FPIOA
from machine import Pin,PWM,UART
from machine import TOUCH


#按键
class KeyState:
    def __init__(self, key, debounce_ms=50):
        self.key = key
        self.last = key.value()
        self.press_time = 0
        self.short_pressed = False
        self.long_pressed = False
        self.long_reported = False
        self.debounce_time = 0
        self.debounce_ms = debounce_ms

    def update(self):
        now = self.key.value()
        current_time = time.ticks_ms()
        if time.ticks_diff(current_time, self.debounce_time) < self.debounce_ms:
            return
        if self.last == 1 and now == 0:
            self.press_time = current_time
            self.long_reported = False
            self.debounce_time = current_time
        elif self.last == 0 and now == 1:
            press_duration = time.ticks_diff(current_time, self.press_time)
            if press_duration < 500:
                self.short_pressed = True
            self.debounce_time = current_time
        elif self.last == 0 and now == 0:
            press_duration = time.ticks_diff(current_time, self.press_time)
            if not self.long_reported and press_duration > 480:
                self.long_pressed = True
                self.long_reported = True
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


class BallDetector:
    def __init__(self, thresholds, roi):
        self.thresholds = thresholds
        self.roi = roi
        self.uart = UART(UART.UART1, 115200)

    def detect(self, img):
        blobs = img.find_blobs([self.thresholds], roi=self.roi,
                                x_stride=2, y_stride=2,
                                pixels_threshold=200, merge=True, margin=True)
        if blobs:
            b = max(blobs, key=lambda b: b.area())
            return [[b.cx(), b.cy(), b.w(), b.h(), 0, 1.0]]
        return []

    def deinit(self):
        pass


if __name__ == "__main__":
    LCD_width = 640
    LCD_height = 480

    # 钢球检测阈值 LAB(L_min,L_max,A_min,A_max,B_min,B_max)
    # 钢球反光呈亮银色：L高, A和B接近0
    THRESHOLD_FILE = "/sdcard/thresholds.txt"

    def load_thresholds():
        """从磁盘加载阈值，如果文件不存在则返回默认值"""
        try:
            with open(THRESHOLD_FILE, "r") as f:
                data = f.read().strip()
                values = [int(v) for v in data.split(",")]
                if len(values) == 6:
                    print("加载已保存的阈值:", tuple(values))
                    return tuple(values)
        except Exception as e:
            print("加载阈值失败，使用默认值:", e)
        return (38,67,-10,11,-22,25)

    def save_thresholds(t):
        """将阈值保存到磁盘"""
        try:
            with open(THRESHOLD_FILE, "w") as f:
                f.write(",".join(str(v) for v in t))
            print("阈值已保存到磁盘:", t)
        except Exception as e:
            print("保存阈值失败:", e)

    thresholds = load_thresholds()

    # 管子区域ROI (x, y, w, h)
    roi = (0, 250, 640, 25)

    sensor = Sensor(width=LCD_width, height=LCD_height)
    sensor.reset()
    sensor.set_framesize(width=LCD_width, height=LCD_height)
    sensor.set_pixformat(Sensor.RGB565)
    Display.init(Display.ST7701, width=LCD_width, height=LCD_height, to_ide=True)
    MediaManager.init()
    sensor.run()

    detector = BallDetector(thresholds, roi)

    #按键初始化

    fpioa = FPIOA()
    fpioa.set_function(34, FPIOA.GPIO34) #key0
    fpioa.set_function(35, FPIOA.GPIO35) #key1
    fpioa.set_function(0, FPIOA.GPIO0)   #key2
    key0 = Pin(34, Pin.IN, pull=Pin.PULL_UP, drive=7)
    key1 = Pin(35, Pin.IN, pull=Pin.PULL_UP, drive=7)
    key2 = Pin(0, Pin.IN, pull=Pin.PULL_DOWN, drive=7)

    keys = [key0, key1, key2]
    key_states = [KeyState(k) for k in keys]

    try:
        fps = time.clock()
        cmd = ""
        last_cmd = ""

        screen_x = 320
        target_x = 0
        center_x = 320
        last_x = None
        center_locked = True
        x_list = []   #增加滤波，提高检测稳定性
        mode = 1
        move_state = 0  #模式二移动状态记录, 0表示在中心处, 1表示在+5处, 2表示在-5处
        five_cm = 128

        #阈值调整模式
        flag = 0
        #触摸计数器, 达到一定数值后开启阈值编辑模式, 防止误触
        touch_counter = 0
        #触摸屏初始化
        tp = TOUCH(0)

        while True:
            fps.tick()
            os.exitpoint()

            # 按键检测
            for i, key_state in enumerate(key_states):
                key_state.update()

                if key_state.get_short_press():

                    if i == 0:
                        mode += 1
                        if mode > 2:
                            mode = 1
                            move_state = 0

                    elif i == 1:
                        center_x = screen_x
                        center_locked = True

                    elif i == 2:
                        center_locked = False
                        move_state = 0

            #触摸屏检测
            points = tp.read()
            if len(points) > 0:
                touch_counter += 1
                if touch_counter >= 20:
                    flag = 1
                    touch_counter = 0
                    print(points[0].x)
            else:
                touch_counter -= 2
                touch_counter = max(0, touch_counter)

                if flag == 1:
                    button_color = (150, 150, 150)
                    text_color = (0, 0, 0)

                    #创建一个画布用来绘制按钮
                    img = image.Image(640, 480, image.RGB565)
                    img = img.draw_rectangle(0, 0, 640, 480, color=(255, 255, 255), thickness=2, fill=True)

                    # 按钮--返回，编辑完成后返回
                    img.draw_rectangle(0, 0, 160, 40, color=button_color, thickness=2, fill=True)
                    img.draw_string_advanced(0+50, 0, 30, "返回", color=text_color)

                    # 按钮--切换，切换编辑的阈值对象
                    img.draw_rectangle(640-160, 0, 160, 40, color=button_color, thickness=2, fill=True)
                    img.draw_string_advanced(640-160+50, 0, 30, "切换", color=text_color)

                    # 按钮--归位，滑块归位
                    img.draw_rectangle(0, 480-40, 160, 40, color=button_color, thickness=2, fill=True)
                    img.draw_string_advanced(0+50, 480-40, 30, "归位", color=text_color)

                    # 按钮--保存，将当前阈值添加到阈值列表中
                    img.draw_rectangle(640-160, 480-40, 160, 40, color=button_color, thickness=2, fill=True)
                    img.draw_string_advanced(640-160+50, 480-40, 30, "保存", color=text_color)

                    # 绘制12个滑块的控制
                    for j in [0, 640 - 160]:
                        for i in range(60, 420, 60):
                            img.draw_rectangle(j, i, 160, 40, color=button_color, thickness=2, fill=True)

                    # 定义一个函数，判断按下的按钮是哪一个。滑块按钮左边依次为0-5，右边依次为6-11
                    def witch_key(x, y):
                        if x < 160:
                            if y < 40:
                                return "return"
                            if y > 480 - 40:
                                return "reset"
                            if not y > 60:
                                return None
                            if (y - 60) % 60 < 40:
                                return str((y - 60) // 60)
                        elif x > 640 - 160:
                            if y < 40:
                                return "change"
                            if y > 480 - 40:
                                return "save"
                            if not y > 60:
                                return None
                            if (y - 60) % 60 < 40:
                                return str((y - 60) // 60 + 6)
                        return None

                    # 可以调多个阈值
                    threshold_mode = 'ball'
                    threshold_current = [0, 255, 0, 255, 0, 255]

                    # 只拍一帧缓存下来，后续只在阈值变化时重新二值化
                    snap = sensor.snapshot(chn=CAM_CHN_ID_0)
                    snap_roi = snap.copy(roi=roi)
                    last_threshold = None

                    def update_preview():
                        """用缓存的单帧按当前阈值重新二值化并绘制到画布上"""
                        global last_threshold
                        tc = tuple(threshold_current)
                        if tc == last_threshold:
                            return  # 阈值没变，跳过
                        last_threshold = tc
                        img_ = snap_roi.copy()
                        if threshold_mode == 'ball':
                            img_ = img_.binary([[i - 128 for i in threshold_current]])
                            img_ = img_.to_rgb565()
                        x = (640 - img_.width()) // 2
                        y = (480 - img_.height()) // 2
                        img.draw_rectangle(x, y, img_.width(), img_.height(),
                                           color=(255, 255, 255), thickness=2, fill=True)
                        img.draw_image(img_, x, y)
                        # 重绘滑块按钮，防止被预览图像覆盖
                        for j in [0, 640 - 160]:
                            for i in range(60, 420, 60):
                                img.draw_rectangle(j, i, 160, 40, color=button_color, thickness=2, fill=True)

                    update_preview()

                    while True:
                        os.exitpoint()

                        points = tp.read()
                        if len(points) > 0:
                            # 判断按下了哪个键
                            button_ = witch_key(points[0].x, points[0].y)
                            if button_:
                                # 如果是返回键
                                if button_ == "return":
                                    flag = 0
                                    touch_counter = 0
                                    time.sleep_ms(2000)
                                    break
                                # 如果是切换键
                                if button_ == "change":
                                    continue
                                # 如果是归位键
                                elif button_ == "reset":
                                    threshold_current = [0, 255, 0, 255, 0, 255]
                                    update_preview()
                                    img.draw_rectangle(200, 200, 300, 40, color=button_color, thickness=2, fill=True)
                                    img.draw_string_advanced(200, 200, 30, "滑块归零", color=text_color)
                                    Display.show_image(img)
                                    time.sleep_ms(3000)
                                # 如果是保存键
                                elif button_ == "save":
                                    lab_thresholds = tuple(i - 128 for i in threshold_current)
                                    thresholds = lab_thresholds
                                    detector.thresholds = thresholds
                                    save_thresholds(thresholds)
                                    print("保存阈值:", thresholds)
                                    img.draw_rectangle(200, 200, 300, 40, color=button_color, thickness=2, fill=True)
                                    img.draw_string_advanced(200, 200, 30, "保存成功", color=text_color)
                                    Display.show_image(img)
                                    time.sleep_ms(3000)
                                else:
                                    if int(button_) >= 6:
                                        threshold_current[int(button_)-6] = min(255, threshold_current[int(button_)-6]+2)
                                    elif int(button_) < 6:
                                        threshold_current[int(button_)] = max(0, threshold_current[int(button_)]-2)
                                    update_preview()
                                print(threshold_current)
                                Display.show_image(img)

                        Display.show_image(img)

            img = sensor.snapshot()
            res = detector.detect(img)

            #串口发送数据
            if res:
                ball = res[0]
                ball_x = ball[0]

                # 坐标滤波
                x_list.append(ball_x)
                if len(x_list) > 5:
                    x_list.pop(0)

                ball_x = sum(x_list) // len(x_list)

                #计算钢球移动速度
                if last_x is None:
                    speed = 0
                else:
                    speed = ball_x - last_x

                #保存当前坐标，下一帧使用
                last_x = ball_x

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

                #计算偏移数值, 发送控制信号
                offset = target_x - ball_x

#                #死区, 小误差忽略
                if abs(offset)<5:
                    offset=0

                #发送 偏移量,速度
                cmd = "{},{}\n".format(offset, speed)
                if cmd != last_cmd:
                    print("发送:", cmd)
                    detector.uart.write(cmd.encode())
                    last_cmd = cmd

                print("发送:", cmd)
                detector.uart.write(cmd.encode())

                #绘制钢球中心点
                img.draw_cross(int(ball_x), int(ball[1]), color=(255,0,255,0), size=10, thickness=1)

            #显示fps
            img.draw_string_advanced(10, 440, 30, "FPS: %.2f" % fps.fps(), color=(255, 255, 0, 0))
            #显示当前模式
            img.draw_string_advanced(10, 10, 30, "M:%d S:%d" % (mode, move_state), color=(255,255,0,0))
            #画roi区域做基准
            img.draw_line(0, 250, 640, 250, color=(255, 255, 0, 0), thickness=1)
            img.draw_line(0, 275, 640, 275, color=(255, 255, 0, 0), thickness=1)
            if center_locked:
                img.draw_line(int(center_x), 0, int(center_x), 480, color=(255,255,0,0), thickness=1)
            Display.show_image(img)
            gc.collect()

    except Exception as e:
        print(e)
    finally:
        detector.deinit()
        if isinstance(sensor, Sensor):
            sensor.stop()
        Display.deinit()
        os.exitpoint(os.EXITPOINT_ENABLE_SLEEP)
        time.sleep_ms(100)
        MediaManager.deinit()
