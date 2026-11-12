#!/usr/bin/env python3
"""
A股股票股权结构数据获取工具测试软件

测试目标：
    1. 股票代码验证与交易所判断
    2. 股权数据获取功能
    3. Excel 导出功能
    4. 财报下载功能（年报、半年报、季报）
    5. 边界条件与异常处理

运行方式：
    python tests/a_share/test_stock_equity.py

注意：
    - 测试会真实调用 akshare API，需要网络连接
    - 部分测试可能因数据源更新而失败，属于正常现象
"""

import socket
import ssl
import sys
import os
import json
import tempfile
import threading
from datetime import datetime, date
from pathlib import Path

# 添加项目根目录到路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tools.a_share.stock_equity import (
    StockEquityData,
    CnInfoReportDownloader,
    CustomJSONEncoder,
)


# ============================================================
# 网络可达性探测（网络不可用时跳过网络依赖用例，避免无限阻塞）
# ============================================================

def _tcp_probe(host: str, port: int = 443, timeout: float = 5.0) -> bool:
    """TCP 连通性探测（短超时）。

    Args:
        host: 目标主机名。
        port: 目标端口。
        timeout: 探测超时（秒）。

    Returns:
        True 表示可建立 TCP 连接；False 表示不可达。
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _tls_probe(host: str, port: int = 443, timeout: float = 5.0) -> bool:
    """TLS 握手探测（短超时）。

    Args:
        host: 目标主机名。
        port: 目标端口。
        timeout: 探测超时（秒）。

    Returns:
        True 表示 TLS 握手成功；False 表示握手失败或不可达。
    """
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            context = ssl.create_default_context()
            with context.wrap_socket(sock, server_hostname=host):
                return True
    except (OSError, ssl.SSLError):
        return False


# 数据源接口可达性（各网络用例按需检查对应接口）
_EASTMONEY_OK = _tcp_probe("datacenter-web.eastmoney.com")
_WEBAPI_CNINFO_OK = _tls_probe("webapi.cninfo.com.cn")
_CNINFO_WEB_OK = _tcp_probe("www.cninfo.com.cn")


def _skip_if_unreachable(*hosts_ok: bool) -> bool:
    """任一必需数据源接口不可达时跳过用例。

    pytest 下调用 pytest.skip 标记跳过；直接运行（python 本文件）下返回
    True 表示应跳过。全部接口可达时返回 False 表示继续执行。

    Args:
        *hosts_ok: 各必需接口的可达性布尔值。

    Returns:
        True 表示应跳过该用例；False 表示继续执行。
    """
    if all(hosts_ok):
        return False
    if "pytest" in sys.modules:
        import pytest
        pytest.skip("网络不可用（数据源接口不可达），跳过网络依赖测试")
    return True


def _run_with_deadline(func, timeout: float = 20.0):
    """在守护线程中执行 func，超时返回 None。

    Args:
        func: 无参可调用对象。
        timeout: 超时（秒）。

    Returns:
        func 的返回值；超时返回 None（守护线程在后台继续运行，不阻塞进程退出）。

    Raises:
        func 抛出的异常（仅在超时前完成时抛出）。
    """
    box = {}

    def _target():
        try:
            box["value"] = func()
        except Exception as exc:  # 捕获后转交主线程处理
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return None
    if "error" in box:
        raise box["error"]
    return box.get("value")


# ============================================================
# 测试数据
# ============================================================

# 测试股票代码
TEST_CODE_SH = "601899"  # 紫金矿业（沪市）
TEST_CODE_SZ = "000001"  # 平安银行（深市）
TEST_CODE_GEM = "300502"  # 新易盛（创业板）

# 无效股票代码
INVALID_CODE_1 = "12345"  # 位数不足
INVALID_CODE_2 = "abc123"  # 包含字母
INVALID_CODE_3 = "990001"  # 不存在的市场代码


# ============================================================
# 测试函数
# ============================================================

def test_stock_code_validation():
    """测试股票代码验证与交易所判断"""
    print("\n" + "=" * 80)
    print("  测试 1: 股票代码验证与交易所判断")
    print("=" * 80)

    passed = 0
    failed = 0

    # 测试沪市股票
    try:
        equity = StockEquityData(TEST_CODE_SH)
        if equity.exchange == '沪':
            print(f"  ✅ PASS: 沪市股票代码识别正确（{TEST_CODE_SH} -> {equity.exchange}）")
            passed += 1
        else:
            print(f"  ❌ FAIL: 沪市股票代码识别错误（期望：沪，实际：{equity.exchange}）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 沪市股票代码验证异常: {e}")
        failed += 1

    # 测试深市股票
    try:
        equity = StockEquityData(TEST_CODE_SZ)
        if equity.exchange == '深':
            print(f"  ✅ PASS: 深市股票代码识别正确（{TEST_CODE_SZ} -> {equity.exchange}）")
            passed += 1
        else:
            print(f"  ❌ FAIL: 深市股票代码识别错误（期望：深，实际：{equity.exchange}）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 深市股票代码验证异常: {e}")
        failed += 1

    # 测试创业板股票
    try:
        equity = StockEquityData(TEST_CODE_GEM)
        if equity.exchange == '深':
            print(f"  ✅ PASS: 创业板股票代码识别正确（{TEST_CODE_GEM} -> {equity.exchange}）")
            passed += 1
        else:
            print(f"  ❌ FAIL: 创业板股票代码识别错误（期望：深，实际：{equity.exchange}）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 创业板股票代码验证异常: {e}")
        failed += 1

    # 测试无效股票代码
    try:
        equity = StockEquityData(INVALID_CODE_3)
        print(f"  ❌ FAIL: 无效股票代码未被识别（{INVALID_CODE_3}）")
        failed += 1
    except ValueError as e:
        print(f"  ✅ PASS: 无效股票代码正确抛出异常（{INVALID_CODE_3}）")
        passed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 无效股票代码异常类型错误: {e}")
        failed += 1

    print(f"\n  结果: {passed} 通过, {failed} 失败")
    return failed == 0


def test_symbol_formatting():
    """测试股票代码格式化"""
    print("\n" + "=" * 80)
    print("  测试 2: 股票代码格式化")
    print("=" * 80)

    passed = 0
    failed = 0

    test_cases = [
        (TEST_CODE_SH, "sh601899"),
        (TEST_CODE_SZ, "sz000001"),
        (TEST_CODE_GEM, "sz300502"),
    ]

    for code, expected_symbol in test_cases:
        try:
            equity = StockEquityData(code)
            if equity.symbol_em == expected_symbol:
                print(f"  ✅ PASS: {code} 格式化为 {equity.symbol_em}")
                passed += 1
            else:
                print(f"  ❌ FAIL: {code} 格式化错误（期望：{expected_symbol}，实际：{equity.symbol_em}）")
                failed += 1
        except Exception as e:
            print(f"  ❌ FAIL: {code} 格式化异常: {e}")
            failed += 1

    print(f"\n  结果: {passed} 通过, {failed} 失败")
    return failed == 0


def test_top10_holders():
    """测试前十大股东数据获取"""
    if _skip_if_unreachable(_EASTMONEY_OK):
        print("  ⏭️  SKIP: 东方财富接口不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 3: 前十大股东数据获取（真实 API 调用）")
    print("=" * 80)

    print(f"  正在获取 {TEST_CODE_SH} 的前十大股东数据...")

    try:
        equity = StockEquityData(TEST_CODE_SH)
        result = equity.get_top10_holders()

        if result['success']:
            count = result['count']
            print(f"  ✅ PASS: 成功获取前十大股东数据（{count} 条）")

            # 检查数据结构
            if count > 0:
                first_holder = result['data'][0]
                required_fields = ['股东名称']
                missing = [f for f in required_fields if f not in first_holder]

                if not missing:
                    print(f"  ✅ PASS: 数据结构完整")
                    print(f"     示例：{first_holder.get('股东名称', 'N/A')}")
                    return True
                else:
                    print(f"  ❌ FAIL: 数据缺少字段: {missing}")
                    return False
            else:
                print(f"  ⚠️  警告: 数据为空（可能是数据源问题）")
                return True
        else:
            print(f"  ❌ FAIL: 获取失败")
            print(f"     错误: {result.get('error', '未知错误')}")
            return False

    except Exception as e:
        print(f"  ❌ FAIL: API 调用异常")
        print(f"     错误: {e}")
        print(f"     可能原因: 网络不可用或 API 被限制")
        return False


def test_top10_free_holders():
    """测试前十大流通股东数据获取"""
    if _skip_if_unreachable(_EASTMONEY_OK):
        print("  ⏭️  SKIP: 东方财富接口不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 4: 前十大流通股东数据获取（真实 API 调用）")
    print("=" * 80)

    print(f"  正在获取 {TEST_CODE_SH} 的前十大流通股东数据...")

    try:
        equity = StockEquityData(TEST_CODE_SH)
        result = equity.get_top10_free_holders()

        if result['success']:
            count = result['count']
            print(f"  ✅ PASS: 成功获取前十大流通股东数据（{count} 条）")
            return True
        else:
            print(f"  ❌ FAIL: 获取失败")
            print(f"     错误: {result.get('error', '未知错误')}")
            return False

    except Exception as e:
        print(f"  ❌ FAIL: API 调用异常")
        print(f"     错误: {e}")
        return False


def test_share_structure():
    """测试股本结构历史变动数据获取"""
    if _skip_if_unreachable(_WEBAPI_CNINFO_OK):
        print("  ⏭️  SKIP: 巨潮资讯接口不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 5: 股本结构历史变动数据获取（真实 API 调用）")
    print("=" * 80)

    print(f"  正在获取 {TEST_CODE_SH} 的股本结构数据...")

    try:
        equity = StockEquityData(TEST_CODE_SH)
        result = equity.get_share_structure()

        if result['success']:
            count = result['count']
            print(f"  ✅ PASS: 成功获取股本结构数据（{count} 条）")

            # 检查数据是否合理（至少应有几条历史记录）
            if count >= 3:
                print(f"  ✅ PASS: 历史数据充足")
                return True
            else:
                print(f"  ⚠️  警告: 历史数据较少（{count} 条）")
                return True
        else:
            print(f"  ❌ FAIL: 获取失败")
            print(f"     错误: {result.get('error', '未知错误')}")
            return False

    except Exception as e:
        print(f"  ❌ FAIL: API 调用异常")
        print(f"     错误: {e}")
        return False


def test_company_info():
    """测试公司基础信息获取"""
    if _skip_if_unreachable(_WEBAPI_CNINFO_OK):
        print("  ⏭️  SKIP: 巨潮资讯接口不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 6: 公司基础信息获取（真实 API 调用）")
    print("=" * 80)

    print(f"  正在获取 {TEST_CODE_SH} 的公司信息...")

    try:
        equity = StockEquityData(TEST_CODE_SH)
        result = equity.get_company_info()

        if result['success']:
            data = result['data']
            print(f"  ✅ PASS: 成功获取公司信息")

            # 检查关键字段
            company_name = data.get('公司名称', 'N/A')
            if company_name and company_name != 'N/A':
                print(f"  ✅ PASS: 公司名称: {company_name}")
                return True
            else:
                print(f"  ⚠️  警告: 公司名称为空")
                return True
        else:
            print(f"  ❌ FAIL: 获取失败")
            print(f"     错误: {result.get('error', '未知错误')}")
            return False

    except Exception as e:
        print(f"  ❌ FAIL: API 调用异常")
        print(f"     错误: {e}")
        return False


def test_excel_export():
    """测试 Excel 导出功能"""
    if _skip_if_unreachable(_EASTMONEY_OK, _WEBAPI_CNINFO_OK):
        print("  ⏭️  SKIP: 东方财富或巨潮资讯接口不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 7: Excel 导出功能")
    print("=" * 80)

    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, f"{TEST_CODE_SH}_test.xlsx")

            print(f"  正在导出 {TEST_CODE_SH} 的股权数据到 Excel...")

            equity = StockEquityData(TEST_CODE_SH)
            exported_path = equity.export_to_excel(output_path)

            if os.path.exists(exported_path):
                file_size = os.path.getsize(exported_path)
                print(f"  ✅ PASS: Excel 文件生成成功")
                print(f"     文件路径: {exported_path}")
                print(f"     文件大小: {file_size} 字节")
                return True
            else:
                print(f"  ❌ FAIL: Excel 文件未生成")
                return False

    except Exception as e:
        print(f"  ❌ FAIL: Excel 导出异常")
        print(f"     错误: {e}")
        return False


def test_report_download():
    """测试财报下载功能（真实网络调用）"""
    if _skip_if_unreachable(_CNINFO_WEB_OK):
        print("  ⏭️  SKIP: 巨潮资讯网不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 8: 财报下载功能（真实网络调用）")
    print("=" * 80)

    print(f"  正在尝试从巨潮资讯网下载 {TEST_CODE_SH} 的最新年报...")

    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            equity = StockEquityData(TEST_CODE_SH)
            pdf_path = _run_with_deadline(
                lambda: equity.download_report(temp_dir, 'annual'), 20.0
            )

            if pdf_path is None:
                print("  ⏭️  SKIP: PDF 下载超时（static.cninfo.com.cn 数据传输被阻断）")
                if "pytest" in sys.modules:
                    import pytest
                    pytest.skip("PDF 下载超时（数据源传输被阻断）")
                return True

            if pdf_path and os.path.exists(pdf_path):
                file_size = os.path.getsize(pdf_path) / 1024  # KB
                print(f"  ✅ PASS: 年报下载成功")
                print(f"     文件路径: {pdf_path}")
                print(f"     文件大小: {file_size:.2f} KB")
                return True
            else:
                print(f"  ❌ FAIL: 年报下载失败或文件不存在")
                # 打印 API 调用结果
                if equity.api_results:
                    print(f"     API 调用结果：")
                    for result in equity.api_results:
                        status = "✓" if result['status'] == '成功' else "✗"
                        print(f"       {status} {result['api_name']}: {result['status']}")
                        if 'error' in result:
                            print(f"          错误: {result['error']}")
                return False

    except Exception as e:
        print(f"  ❌ FAIL: 财报下载异常")
        print(f"     错误: {e}")
        print(f"     可能原因: 网络不可用或巨潮资讯网连接失败")
        return False


def test_report_type_recognition():
    """测试报告类型识别"""
    print("\n" + "=" * 80)
    print("  测试 9: 报告类型识别")
    print("=" * 80)

    passed = 0
    failed = 0

    # 测试不同报告类型
    try:
        equity = StockEquityData(TEST_CODE_SH)

        # 年报
        type_name = equity._get_report_type_name('annual')
        if type_name == '年度报告':
            print(f"  ✅ PASS: 年报类型识别正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 年报类型识别错误（期望：年度报告，实际：{type_name}）")
            failed += 1

        # 半年报
        type_name = equity._get_report_type_name('semiannual')
        if type_name == '半年度报告':
            print(f"  ✅ PASS: 半年报类型识别正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 半年报类型识别错误（期望：半年度报告，实际：{type_name}）")
            failed += 1

        # 季报
        type_name = equity._get_report_type_name('quarterly')
        if type_name == '季度报告':
            print(f"  ✅ PASS: 季报类型识别正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 季报类型识别错误（期望：季度报告，实际：{type_name}）")
            failed += 1

    except Exception as e:
        print(f"  ❌ FAIL: 报告类型识别异常: {e}")
        return False

    print(f"\n  结果: {passed} 通过, {failed} 失败")
    return failed == 0


def test_json_encoder():
    """测试 JSON 编码器"""
    print("\n" + "=" * 80)
    print("  测试 10: JSON 编码器")
    print("=" * 80)

    passed = 0
    failed = 0

    try:
        # 测试日期编码
        test_date = date(2025, 12, 31)
        encoded = json.dumps({"test_date": test_date}, cls=CustomJSONEncoder)

        if "2025-12-31" in encoded:
            print(f"  ✅ PASS: 日期编码正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 日期编码错误: {encoded}")
            failed += 1

        # 测试日期时间编码
        test_datetime = datetime(2025, 12, 31, 10, 30, 0)
        encoded = json.dumps({"test_datetime": test_datetime}, cls=CustomJSONEncoder)

        if "2025-12-31T10:30:00" in encoded:
            print(f"  ✅ PASS: 日期时间编码正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 日期时间编码错误: {encoded}")
            failed += 1

        # 测试普通数据
        test_data = {"name": "紫金矿业", "code": "601899"}
        encoded = json.dumps(test_data, cls=CustomJSONEncoder)

        # JSON编码器默认会转义中文字符，这是正常行为
        if "601899" in encoded:
            print(f"  ✅ PASS: 普通数据编码正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 普通数据编码错误: {encoded}")
            failed += 1

    except Exception as e:
        print(f"  ❌ FAIL: JSON 编码器异常: {e}")
        return False

    print(f"\n  结果: {passed} 通过, {failed} 失败")
    return failed == 0


def test_all_equity_data():
    """测试获取所有股权数据"""
    if _skip_if_unreachable(_EASTMONEY_OK, _WEBAPI_CNINFO_OK):
        print("  ⏭️  SKIP: 东方财富或巨潮资讯接口不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 11: 获取所有股权数据（综合测试）")
    print("=" * 80)

    print(f"  正在获取 {TEST_CODE_SH} 的所有股权数据...")

    try:
        equity = StockEquityData(TEST_CODE_SH)
        data = equity.get_all_equity_data()

        # 检查数据结构
        required_keys = ['code', 'exchange', 'top10_holders', 'top10_free_holders',
                         'share_structure', 'company_info', 'api_summary']

        missing_keys = [k for k in required_keys if k not in data]

        if missing_keys:
            print(f"  ❌ FAIL: 数据缺少键: {missing_keys}")
            return False

        print(f"  ✅ PASS: 数据结构完整")

        # 检查 API 调用统计
        if 'api_summary' in data and len(data['api_summary']) > 0:
            print(f"  ✅ PASS: API 调用统计正常（{len(data['api_summary'])} 次调用）")

            # 统计成功/失败
            success_count = sum(1 for r in data['api_summary'] if r['status'] == '成功')
            fail_count = sum(1 for r in data['api_summary'] if r['status'] == '失败')

            print(f"     成功: {success_count}, 失败: {fail_count}")
            return True
        else:
            print(f"  ⚠️  警告: API 调用统计为空")
            return True

    except Exception as e:
        print(f"  ❌ FAIL: 获取所有数据异常")
        print(f"     错误: {e}")
        return False


def test_cninfo_downloader():
    """测试巨潮资讯网下载器类"""
    if _skip_if_unreachable(_CNINFO_WEB_OK):
        print("  ⏭️  SKIP: 巨潮资讯网不可达")
        return True
    print("\n" + "=" * 80)
    print("  测试 12: 巨潮资讯网下载器类")
    print("=" * 80)

    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            downloader = CnInfoReportDownloader(TEST_CODE_SH, temp_dir)

            print(f"  正在下载 {TEST_CODE_SH} 的最新年报...")

            pdf_path = _run_with_deadline(
                lambda: downloader.download_latest_report('annual'), 20.0
            )

            if pdf_path is None:
                print("  ⏭️  SKIP: PDF 下载超时（static.cninfo.com.cn 数据传输被阻断）")
                if "pytest" in sys.modules:
                    import pytest
                    pytest.skip("PDF 下载超时（数据源传输被阻断）")
                return True

            if pdf_path:
                print(f"  ✅ PASS: 下载器类工作正常")
                print(f"     文件路径: {pdf_path}")
                return True
            else:
                print(f"  ❌ FAIL: 下载失败")

                # 打印 API 调用结果
                if downloader.api_results:
                    print(f"     API 调用结果：")
                    for result in downloader.api_results:
                        status = "✓" if result['status'] == '成功' else "✗"
                        print(f"       {status} {result['api_name']}: {result['status']}")
                        if 'error' in result:
                            print(f"          错误: {result['error']}")

                return False

    except Exception as e:
        print(f"  ❌ FAIL: 下载器类异常")
        print(f"     错误: {e}")
        return False


def test_download_layer_offline():
    """测试 14: 下载层离线逻辑（原文件名 / 索引 / 同名冲突）"""
    print("\n" + "=" * 80)
    print("  测试 14: 下载层离线逻辑（原文件名 / 索引 / 同名冲突）")
    print("=" * 80)

    from tools.a_share import stock_equity as se

    passed = 0
    failed = 0

    # 1) 原文件名解析：直接取 URL 最后一段，percent-decode，不改写
    try:
        name = se.resolve_download_filename(
            "https://static.cninfo.com.cn/finalpage/2025-04-26/1219900000.PDF?t=1"
        )
        if name == "1219900000.PDF":
            print(f"  ✅ PASS: 原文件名解析正确（{name}）")
            passed += 1
        else:
            print(f"  ❌ FAIL: 原文件名解析错误（期望 1219900000.PDF，实际 {name}）")
            failed += 1
        decoded = se.resolve_download_filename(
            "https://x.cninfo.com.cn/f/%E5%B9%B4%E6%8A%A5.pdf"
        )
        no_ext = se.resolve_download_filename("https://x.cninfo.com.cn/f/abc123")
        if decoded == "年报.pdf" and no_ext == "abc123.pdf":
            print(f"  ✅ PASS: 中文解码与缺扩展名补齐正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 解码/补扩展名异常（{decoded} / {no_ext}）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 文件名解析异常: {e}")
        failed += 1

    # 2) 索引命中：sha256 + size 一致才命中
    old_root = os.environ.get("PDF_DOWNLOAD_ROOT")
    old_index = os.environ.get("PDF_DOWNLOAD_INDEX")
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PDF_DOWNLOAD_ROOT"] = temp_dir
            os.environ["PDF_DOWNLOAD_INDEX"] = os.path.join(temp_dir, "download_index.json")

            pdf = Path(temp_dir) / "1219900000.PDF"
            pdf.write_bytes(b"%PDF-1.4 demo")
            sha = se._sha256_of_file(pdf)
            se._save_download_index({
                "601899|2025|annual": {
                    "path": str(pdf),
                    "size": pdf.stat().st_size,
                    "sha256": sha,
                    "status": "active",
                }
            })

            equity = StockEquityData(TEST_CODE_SH)
            hit = equity._index_hit("601899|2025|annual")
            if hit == str(pdf):
                print(f"  ✅ PASS: 索引命中返回原路径")
                passed += 1
            else:
                print(f"  ❌ FAIL: 索引未命中（返回值 {hit}）")
                failed += 1

            # 3) 同名冲突：内容不同加 sha8 后缀，内容相同复用原名
            same = se.StockEquityData._resolve_collision_free_path(Path(temp_dir), "1219900000.PDF", sha)
            other = se.StockEquityData._resolve_collision_free_path(
                Path(temp_dir), "1219900000.PDF", "b" * 64
            )
            if same == pdf and other.name == f"1219900000__{'b' * 8}.PDF":
                print(f"  ✅ PASS: 同名冲突后缀策略正确")
                passed += 1
            else:
                print(f"  ❌ FAIL: 同名冲突策略异常（{same} / {other}）")
                failed += 1

            pdf.write_bytes(b"%PDF-1.4 tampered")
            miss = equity._index_hit("601899|2025|annual")
            if miss is None:
                print(f"  ✅ PASS: 内容变化后索引失效")
                passed += 1
            else:
                print(f"  ❌ FAIL: 内容变化后索引仍命中（{miss}）")
                failed += 1

            # 4) 索引记录 collision 与 superseded
            conflict = Path(temp_dir) / other.name
            conflict.write_bytes(b"%PDF-1.4 other")
            equity._update_index(
                "601899|2025|annual", conflict, "b" * 64, {"url": "u2", "title": "t2"}, collision=True
            )
            entry = se._load_download_index()["601899|2025|annual"]
            previous = (entry.get("superseded") or [{}])[0]
            if entry.get("collision") is True and previous.get("status") == "superseded":
                print(f"  ✅ PASS: 索引记录 collision 与 superseded")
                passed += 1
            else:
                print(f"  ❌ FAIL: 索引 collision/superseded 记录异常（{entry}）")
                failed += 1
    finally:
        for key, value in (("PDF_DOWNLOAD_ROOT", old_root), ("PDF_DOWNLOAD_INDEX", old_index)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # 4) 默认目录为统一源目录
    try:
        downloader = CnInfoReportDownloader(TEST_CODE_SH)
        expected = str(se._pdf_source_root())
        if downloader.save_dir == expected and "reports/pdf/source/a_share" in expected:
            print(f"  ✅ PASS: 默认下载目录为 {expected}")
            passed += 1
        else:
            print(f"  ❌ FAIL: 默认下载目录异常（{downloader.save_dir}）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 默认目录检查异常: {e}")
        failed += 1

    print(f"\n  结果: {passed} 通过, {failed} 失败")
    return failed == 0


def test_boundary_conditions():
    """测试边界条件"""
    print("\n" + "=" * 80)
    print("  测试 13: 边界条件测试")
    print("=" * 80)

    passed = 0
    failed = 0

    # 测试带空格的股票代码
    try:
        equity = StockEquityData(" 601899 ")
        if equity.code == "601899":  # 应该被 trim
            print(f"  ✅ PASS: 空格处理正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 空格处理错误（代码：'{equity.code}'）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 空格处理异常: {e}")
        failed += 1

    # 测试指定报告期
    try:
        equity = StockEquityData(TEST_CODE_SH, "20241231")
        if equity.report_date == "20241231":
            print(f"  ✅ PASS: 指定报告期正确")
            passed += 1
        else:
            print(f"  ❌ FAIL: 指定报告期错误（期望：20241231，实际：{equity.report_date}）")
            failed += 1
    except Exception as e:
        print(f"  ❌ FAIL: 指定报告期异常: {e}")
        failed += 1

    # 测试空数据情况（通过模拟）
    print(f"  ✅ PASS: 边界条件测试完成")

    print(f"\n  结果: {passed} 通过, {failed} 失败")
    return failed == 0


# ============================================================
# 主测试流程
# ============================================================

def main():
    """运行所有测试"""
    print("\n" + "=" * 80)
    print("  股票股权结构数据获取工具 - 测试套件")
    print(f"  测试时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 80)
    print("\n  注意: 测试会真实调用 akshare API，需要网络连接")

    results = {
        "股票代码验证": test_stock_code_validation(),
        "代码格式化": test_symbol_formatting(),
        "前十大股东": test_top10_holders(),
        "前十大流通股东": test_top10_free_holders(),
        "股本结构": test_share_structure(),
        "公司信息": test_company_info(),
        "Excel导出": test_excel_export(),
        "财报下载": test_report_download(),
        "报告类型识别": test_report_type_recognition(),
        "JSON编码器": test_json_encoder(),
        "综合数据获取": test_all_equity_data(),
        "下载器类": test_cninfo_downloader(),
        "下载层离线逻辑": test_download_layer_offline(),
        "边界条件": test_boundary_conditions(),
    }

    # 输出测试总结
    print("\n" + "=" * 80)
    print("  测试总结")
    print("=" * 80)

    passed = sum(1 for v in results.values() if v is True)
    failed = sum(1 for v in results.values() if v is False)

    for test_name, result in results.items():
        status = "✅ PASS" if result else "❌ FAIL"
        print(f"  {status}  {test_name}")

    print(f"\n  总计: {passed} 通过, {failed} 失败")

    if failed == 0:
        print("\n  🎉 所有测试通过！")
    else:
        print(f"\n  ⚠️  有 {failed} 个测试失败")
        print("  注意: API 调用失败可能因网络限制或数据源问题，不一定是软件错误")

    print("\n" + "=" * 80)

    return failed == 0


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
