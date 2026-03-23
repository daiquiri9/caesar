/*
 * lib_test.h - C 测试框架公共头文件
 *
 * 用法: #include "lib_test.h"
 *
 * 提供宏:
 *   TEST_ASSERT(cond, msg) - 断言宏，失败打印 FAIL 并返回 1
 *   TEST_START(name)       - 测试开始标记
 *   TEST_END()             - 测试结束，打印汇总
 */

#ifndef LIB_TEST_H
#define LIB_TEST_H

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* 断言宏：条件失败时打印 FAIL 并设置失败计数 */
#define TEST_ASSERT(cond, msg) do { \
    _test_total++; \
    if (!(cond)) { \
        fprintf(stderr, "FAIL: %s\n", msg); \
        _test_fail++; \
    } else { \
        printf("PASS: %s\n", msg); \
    } \
} while(0)

/* 全局计数器 */
static int _test_total = 0;
static int _test_fail = 0;

/* 测试开始 */
#define TEST_START(name) do { \
    printf("=== %s ===\n", name); \
    _test_total = 0; \
    _test_fail = 0; \
} while(0)

/* 测试结束，返回退出码 */
#define TEST_END() do { \
    printf("\n--- 结果: %d/%d 通过 ---\n", \
           _test_total - _test_fail, _test_total); \
    return _test_fail > 0 ? 1 : 0; \
} while(0)

#endif /* LIB_TEST_H */
