--->
my_make.sh 使用说明
==================

一键完成：结束旧进程 -> Autotools 配置 -> make -j24 编译 -> make check -> deb 打包 -> 安装 -> 打开安装目录。

常用命令：
  ./my_make.sh                 编译、测试、打包并安装
  SKIP_INSTALL=1 ./my_make.sh  仅编译、测试和打包，不安装
  OPEN_OUTPUT=0 OPEN_INSTALL_DIR=0 ./my_make.sh
                               关闭自动打开目录
  ./my_make.sh clean           清理 build、dist、output

可选环境变量：
  JOBS=8                       覆盖默认并行度 24
  CONFIGURE_ARGS="--prefix=/usr --disable-trustmux"
                               覆盖 configure 参数；修改后先执行 ./my_make.sh clean
  BYOBU_OWNER=用户名           指定数据目录归属用户
  BYOBU_GROUP=组名             指定数据目录归属组

当前构建信息：
  包名：byobu
  版本：7.25
  架构：all
  可执行文件：/usr/bin/byobu
  数据目录：/usr/share/byobu、/usr/share/trustmux
  安装包：output/byobu_7.25_all.deb

安装校验：
  byobu --version
  dpkg-query -W byobu

--->
F12 工作区批量打开
==================

在 Byobu/tmux 窗口中按 F12：
  1. 扫描当前目录（不递归）下的 *.code-workspace 文件，按文件名排序。
  2. 依次读取每个文件的 folders 列表，支持 // 注释、/* */ 注释和尾随逗号。
  3. 相对路径基于 .code-workspace 文件所在目录解析，并规范化为绝对路径。
  4. 目录不存在时报告错误并继续处理其他目录。
  5. 当前会话已有 cwd 完全相同的非 dead pane 时，不新建窗口，只将其窗口重命名。
  6. 不存在相同路径时新建窗口，窗口名和最终选中的 pane 均对应该目录。
  7. 同一路径在多个 workspace 中重复出现时只打开一次。
  8. 完成后显示 opened / reused / failed 数量，并选中最后一个处理的目录。

手动调用：
  $BYOBU_PREFIX/lib/byobu/include/byobu-code-workspace --directory /path/to/project
  $BYOBU_PREFIX/lib/byobu/include/byobu-code-workspace --dry-run --directory /path/to/project

--dry-run 不连接 tmux、不修改窗口，每行输出：操作、绝对路径、窗口名、窗口 ID。


F1~F12 功能键说明
==================

说明：以下为默认配置，实际行为以已安装的 keybindings 和用户自定义为准。
默认后端为 tmux；screen 的绑定有所不同，单独列在下方。
C = Ctrl，S = Shift，M = Alt；组合键需要终端支持对应转义序列。


一、tmux 后端（默认）
-------------------

按键    默认功能
F1      在新窗口打开 tmux 帮助
F2      新建窗口，继承当前 pane 的工作目录
F3      切换到上一个窗口
F4      切换到下一个窗口
F5      重新加载 profile 并刷新状态
F6      detach 当前客户端，会话保持运行
F7      进入 copy/scrollback 模式查看历史
F8      重命名当前窗口
F9      在新窗口打开 Byobu 配置工具
F10     无 Byobu 默认直接绑定，交由终端/X11 处理
F11     无 Byobu 默认直接绑定，交由终端/X11 处理
F12     扫描当前目录的 *.code-workspace，批量打开或复用其中的目录窗口

前缀与转发：
  Ctrl-a 是默认前缀键，之后可接普通 tmux 命令。
  Ctrl-a 再按 F1~F12，会把对应功能键原样发送给当前应用。
  Ctrl-a a 可发送字面量 Ctrl-a。
  S-F12 禁用 Byobu 的 F 键直接绑定，再按 S-F12 可重新启用。

常用组合键：
  S-F1             打开 tmux 帮助（同 F1）
  C-F2 / S-F2      垂直 / 水平分屏
  C-S-F2           新建会话
  S-F3 / S-F4      焦点移到上一个 / 下一个 pane
  C-F3 / C-F4      与上一个 / 下一个 pane 交换位置
  C-S-F3 / C-S-F4  当前窗口前移 / 后移
  M-F5             切换 UTF-8 模式
  S-F5             循环切换状态栏显示内容
  C-F5             重连 SSH、GPG、D-Bus sockets
  C-S-F5           随机更换状态栏配色
  M-F6             detach 除当前客户端外的其他客户端
  S-F6             标记 no-logout 后 detach，避免随后注销
  C-F6             关闭当前 pane
  S-F7             保存历史到 printscreen 并在编辑器中打开
  C-F8             重命名当前会话
  S-F8             循环切换 pane 布局
  M-S-F8           恢复已保存的布局
  C-S-F8           保存当前布局
  S-F9 / C-F9      向所有 pane / 所有窗口发送命令
  M-F9             切换“键盘输入同步到所有 pane”
  M-F11            将当前 pane 拆分为独立窗口
  C-F11            将当前窗口作为水平分屏 join 到上一个窗口
  S-F11            切换当前 pane 缩放（zoom）
  M-F12            启用鼠标支持
  C-S-F12          打开 Mondrian 窗口


二、screen 后端
---------------

按键    默认功能
F1      打开 Byobu 配置工具（与 F9 相同，不是帮助）
F2      新建窗口
F3      切换到上一个窗口
F4      切换到下一个窗口
F5      重新加载 profile
F6      detach 当前会话
F7      进入 copy/scrollback 模式查看历史
F8      重命名当前窗口
F9      打开 Byobu 配置工具
F10     无 Byobu 默认绑定，可能被终端工具栏占用
F11     无 Byobu 默认绑定，可能被终端全屏功能占用
F12     Screen escape/前缀键；不是锁屏

前缀与转发：
  F12 是默认 escape/前缀键，之后可接 Screen 命令。
  F12 $              查看详细状态
  F12 @              打开配置工具
  F12 R              重新加载 profile
  F12 ~              保存历史到 printscreen 并在编辑器中打开
  F12 !              禁用 F 键直接绑定；Ctrl-a ! 可重新启用
  默认配置没有 tmux 那样“前缀后发送 F1~F12”的逐键转发绑定。

常用组合键：
  S-F1               打开 screen 帮助
  C-F2 / S-F2        垂直 / 水平分屏
  S-F3 / S-F4        焦点移到上方 / 下方 pane
  C-F5               重连 SSH、GPG、X sockets
  C-S-F5             选择状态栏背景色
  S-F5               仅保留当前 split，关闭其他 splits
  S-F6               标记 no-logout 后 detach
  C-F6               删除当前 split（部分 tty 不支持）
  S-F7               保存历史到 printscreen 并在编辑器中打开
  C-F8               重命名当前会话
  C-S-F2、C-F3、C-F4、C-S-F3、C-S-F4、S-F8、M-S-F8、C-S-F8、
  S-F9、C-F9、M-F9、M-F11、C-F11、S-F11 均无默认绑定。


三、依据与注意事项
-----------------

默认绑定来源：
  usr/share/byobu/keybindings/f-keys.tmux
  usr/share/byobu/keybindings/f-keys.screen

本文以实际 keybindings 配置为准，未沿用旧 man 页面中“F12 锁屏”的过时描述。
tmux 后端的 F12 现已用于打开工作区，原前缀功能迁移到 Ctrl-a。
Trustmux 是 tmux 的移动客户端，自身没有定义 F1~F12 默认功能，也没有对应的触屏键栏按钮。
部分终端会拦截 F1、F10、F11 或带修饰键的组合键；若功能未生效，应检查终端快捷键设置。

--->
开发F12快捷键功能:
1. 扫描当前目录下的 *.code-workspace 文件如果有，
以 /home/hujin/workspace/odyssey/odyssey.code-workspace 为例:
则依次F2打开 camera-sfw,chi-cdk,xxxx（省略中间部分）,ssc_drivers, 并F8对各自窗口命名
注意: 如果有已经打开的相同路径的子窗口，则不需要打开，重命名即可

--->
开发 ctrl + F12 快捷键功能:
解析 /home/hujin/workspace_agent/tools_commit 下的代码, 把搜索仓库名字生成递交命令的功能实现到当前的快捷键
1. 以第0个子窗口为根目录, 扫描 init 下的 xml
2. 根据xml，搜索当前子窗口的递交命令，打印出来

--->
开发 ctrl + k 快捷键功能:
把当前窗口的 byobu 的会话杀掉

--->
对 ctrl + F12 快捷键功能，做下优化:
1.
当前路径的子窗口功能实测:
/home/hujin/workspace/pandora/amss/LPAIDSP.HT.1.2/adsp_proc/ssc_drivers
输出命令:
"'$BYOBU_PREFIX/lib/byobu/include/byobu-commit-command' returned 1"

做下如下优化:
如果 当前层 搜索不到,则搜索上一层，如果还是搜不到，再搜索上一层，直到 以第0个子窗口为根目录 停止
2. 打印的东西做自动拷贝

--->
把 F12, ctrl + F12， ctrl + k， 3个增加实现的快捷键，放到 byobu 启动后的窗口顶部，以后万一忘记了，我一看顶部就知道这几个快捷键了

--->
实测顶部没有
1. 取消相关实现
2. 开发 ctrl + t 快捷键功能:
ctrl + t 的时候, 弹窗显示 刚才的3个快捷键以及 ctrl + t，以及他们的功能说明


--->
优化 ctrl + t 快捷键功能:
ctrl + F12的功能说明, 根据 init/commit 目录下的xml文件生成命令。表达方式你优化下



--->
1. 
第一个子窗口的左边也加上分隔线

2.
优化 ctrl + v 快捷键功能: 
扫描当前终端里的所有byobu子窗口, 看 "git status"中包含有未递交内容，则对应的子窗口的名字的左边的分隔线颜色设置成浅黄色，分隔线也加粗
如果未递交内容包含 .c/.cpp/.h/.mk/.yaml 这些后缀的，则对应的子窗口的名字的左边的分隔线颜色设置成浅红色，分隔线也加粗

--->
优化 ctrl + v 快捷键功能: 
执行完后，如果git status判断有子窗口是有未递交内容的


--->
开发下这个功能：
鼠标点击子窗口，跳转到对应的子窗口
