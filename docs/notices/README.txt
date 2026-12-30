HeyBox · 第三方组件声明与源码获取
Linux x86_64 / CPython 3.12

本目录补充 Python 轮子未单独提供的库声明。请同时保留安装包内的
DEPENDENCIES.md、vendor 中的许可证及元数据、heybox 中的改编代码许可和
models 中的模型说明。各组件由原作者按各自条款提供。下列路径相对 app/。
pywebrtc-audio 0.2.0 的音频处理依赖另见 pywebrtc-components.txt。

本地音色陆川使用 mili-tts 和 chibi 的 Rust 组件。许可证、词典声明、
推理库、模型与 musl 的上游通知见 notices/mili/。适配器及 Rust 标准库
声明见 notices/heybox-mili-source.zip。

一、原生库及对应源码

HeyBox 使用以下动态库。获取本版安装包时，可在相同发布位置取得下列三个
同名源码附件，文件内容与下列 SHA-256 对应。源码用于检查、修改或重建库，
运行 HeyBox 无需安装源码包。下列上游地址也可用于交叉核对。

ALSA Library 1.2.12 · GNU LGPL 2.1 或更新版本
  vendor/sherpa_onnx.libs/libasound-fb5348bf.so.2.0.0
  GNU LGPL 2.1 见本目录 LGPL-2.1.txt。各文件署名随源码保留。
  alsa-lib-1.2.12.tar.gz
  f067dbba9376e5bbbb417b77751d2a9f2f277c54fb3a2b5c023cc2c7dfb4e3c1
  https://codeload.github.com/alsa-project/alsa-lib/tar.gz/refs/tags/v1.2.12
  sherpa-onnx 使用此标签下的 ./gitcompile 构建，构建参数见
  https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/.github/workflows/build-wheels-linux.yaml

GCC libquadmath · GNU LGPL 2.1 或更新版本
  vendor/numpy.libs/libquadmath-96973f99-934c22de.so.0.0.0
  署名见 vendor/numpy-2.2.6.dist-info/LICENSE.txt，许可见 LGPL-2.1.txt。
  gcc-4.8.5-44.el7.src.rpm
  642c4085f6af9565e39583e54a9d7a5d9e6b93dd8c8e9474aec8a892d6c7aa36
  https://vault.centos.org/7.9.2009/os/Source/SPackages/gcc-4.8.5-44.el7.src.rpm

GCC libgfortran · GNU GPL 3.0 或更新版本及 GCC Runtime Library Exception 3.1
  vendor/numpy.libs/libgfortran-040039e1-0352e75f.so.5.0.0
  署名、GPL 全文和运行库例外见 vendor/numpy-2.2.6.dist-info/LICENSE.txt。
  gcc-libraries-8.3.1-2.1.1.el7.src.rpm
  cf2a1d2c2e5a56eb2e495c2638e64769b73db07555e1f7ce34cbd9feff6891f5
  https://vault.centos.org/7.9.2009/os/Source/SPackages/gcc-libraries-8.3.1-2.1.1.el7.src.rpm

两个 CentOS 源码 RPM 内含构建用的 spec 和补丁。HeyBox 使用上游轮子提供
的共享库，未自行修改这些库。轮子为隔离依赖调整了文件名和动态链接信息。
在适用 LGPL 的范围内，允许为个人使用修改程序并为调试这些修改进行逆向
工程。可用兼容 ABI 的库替换上述 LGPL 库。自行重建时保留上列相对路径、
依赖名和兼容的导出符号。各库的具体条件及无担保声明以随附许可为准。

二、ONNX Runtime 与 sherpa-onnx

ONNX Runtime 1.28.2 · MIT
  vendor/sherpa_onnx/lib/libonnxruntime.so
  本目录 onnxruntime-LICENSE.txt 和 onnxruntime-ThirdPartyNotices.txt
  分别来自对应版本的 LICENSE 和 ThirdPartyNotices.txt。
  https://github.com/microsoft/onnxruntime/tree/v1.28.2
  https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/cmake/onnxruntime-linux-x86_64.cmake
  https://github.com/csukuangfj/onnxruntime-libs/releases/download/v1.28.2/onnxruntime-linux-x64-glibc2_17-Release-1.28.2.zip
  轮子所含 libonnxruntime.so 与上述 ZIP 内的库相同，SHA-256 为
  4b3607aebd1784b26b6f9b20e4bd974c7ab8287043e4d095cb7d2cb40b5e566e
  打包流程见
  https://github.com/csukuangfj/onnxruntime-libs/blob/v1.28.2/.github/workflows/linux-shared-217.yaml

Eigen · Mozilla Public License 2.0
  ONNX Runtime 的第三方声明内含 MPL 2.0 全文。依照该许可取得 Eigen 对应
  源码时，可直接下载下列归档。构建使用的两个补丁和应用方式也列于下方。
  https://github.com/eigen-mirror/eigen/archive/1d8b82b0740839c0de7f1242a3585e3390ff5f33/eigen-1d8b82b0740839c0de7f1242a3585e3390ff5f33.zip
  https://github.com/microsoft/onnxruntime/blob/v1.28.2/cmake/patches/eigen/s390x-build.patch
  https://github.com/microsoft/onnxruntime/blob/v1.28.2/cmake/patches/eigen/s390x-build-werror.patch
  https://github.com/microsoft/onnxruntime/blob/v1.28.2/cmake/external/eigen.cmake

sherpa-onnx 与 sherpa-onnx-core 2.0.4 · Apache License 2.0
  许可全文见 vendor/sherpa_onnx-2.0.4.dist-info/licenses/LICENSE。
  下列补充声明按上游构建所选版本整理，部分功能可能未在此平台启用。
  https://github.com/k2-fsa/sherpa-onnx/tree/v2.0.4/cmake

  sherpa-onnx-components.txt 包含 pybind11、nlohmann/json、hclust-cpp、
  OpenFst、KissFFT 和 utf8proc 的许可与署名。文件内含对应上游版本的链接。

  kaldi-LICENSE.txt 含下列项目的共同署名说明和 Apache License 2.0。
  https://github.com/csukuangfj/kaldi-hmm-gmm/tree/v1.4.0
  https://github.com/csukuangfj/kaldi_native_io/tree/v1.23.2
  https://github.com/k2-fsa/kaldifst/tree/v1.9.2

  以下项目也适用 Apache License 2.0。
  https://github.com/k2-fsa/kaldi-decoder/tree/v0.6.5
  https://github.com/csukuangfj/kaldi-native-fbank/tree/v1.23.3
  https://github.com/pkufool/simple-sentencepiece/tree/v0.7

三、数值计算与外部函数调用

OpenBLAS 0.3.29 及内含的 LAPACK
  vendor/numpy.libs/libscipy_openblas64_-56d6093b.so
  许可与署名见 vendor/numpy-2.2.6.dist-info/LICENSE.txt。
  https://github.com/OpenMathLib/OpenBLAS/tree/v0.3.29
  https://github.com/MacPython/openblas-libs/tree/v0.3.29.0.0

libffi 3.4.6 · MIT
  CFFI 2.1.1 的 Linux 轮子静态链接此库，见 libffi-LICENSE.txt。
  https://github.com/libffi/libffi/tree/v3.4.6
  https://github.com/python-cffi/cffi/blob/v2.1.1/.github/workflows/ci.yaml

四、实时语音链路

WebRTC APM、Abseil、JsonCpp 与 pybind11 的声明见 pywebrtc-components.txt。
pywebrtc-audio 0.2.0 的 LICENSE 和 NOTICE 随轮子保留。
WebSocket 客户端的声明见 vendor/websockets-16.0.dist-info/licenses/LICENSE。
