/*
 * lib_test.h - C 测试框架公共头文件
 *
 * 用法: #include "lib_test.h"
 *
 * 提供宏:
 *   TEST_ASSERT(cond, msg) - 断言宏，失败打印 FAIL 并返回 1
 *   TEST_START(name)       - 测试开始标记（同时注册崩溃诊断 handler）
 *   TEST_END()             - 测试结束，打印汇总
 */

#ifndef LIB_TEST_H
#define LIB_TEST_H

#include <execinfo.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* ---- 崩溃诊断 ---- */
/* SIGSEGV/SIGABRT handler: 打印 backtrace 到 stderr 后退出 */
static void _test_crash_handler(int sig) {
  void *frames[64];
  int n = backtrace(frames, 64);
  fprintf(stderr, "\n*** CRASH: signal %d ***\n", sig);
  backtrace_symbols_fd(frames, n, 2); /* fd 2 = stderr */
  _exit(128 + sig);
}

static void _test_install_crash_handler(void) {
  signal(SIGSEGV, _test_crash_handler);
  signal(SIGABRT, _test_crash_handler);
  signal(SIGBUS, _test_crash_handler);
}

/* 断言宏：条件失败时打印 FAIL 并设置失败计数 */
#define TEST_ASSERT(cond, msg)                                                 \
  do {                                                                         \
    _test_total++;                                                             \
    if (!(cond)) {                                                             \
      fprintf(stderr, "FAIL: %s\n", msg);                                      \
      _test_fail++;                                                            \
    } else {                                                                   \
      printf("PASS: %s\n", msg);                                               \
    }                                                                          \
  } while (0)

/* 全局计数器 */
static int _test_total = 0;
static int _test_fail = 0;

/* 测试开始（自动注册崩溃 handler） */
#define TEST_START(name)                                                       \
  do {                                                                         \
    _test_install_crash_handler();                                             \
    printf("=== %s ===\n", name);                                              \
    _test_total = 0;                                                           \
    _test_fail = 0;                                                            \
  } while (0)

/* 测试结束，返回退出码 */
#define TEST_END()                                                             \
  do {                                                                         \
    printf("\n--- 结果: %d/%d 通过 ---\n", _test_total - _test_fail,           \
           _test_total);                                                       \
    return _test_fail > 0 ? 1 : 0;                                             \
  } while (0)

#endif /* LIB_TEST_H */
