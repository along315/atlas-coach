"""从题源检索对比开始，完成一份真实的合成销售练习并查看五维评分。"""

from collections.abc import Callable

from playwright.sync_api import Page, expect


def plan_exam(page: Page, shot: Callable[[str], None]) -> None:
    """在 Page 的训练配置页生成单题练习，通过 shot(str) 保存预览，无返回值。

    题源不足或基线缺失时抛 AssertionError；页面操作超时抛 TimeoutError，截图错误向上传递。
    """
    expect(page.get_by_role("heading", name="训练目标")).to_be_visible()
    page.get_by_role("button", name="商品介绍", exact=True).click()
    page.get_by_label("题目数量").select_option("1")
    # 等待条件变化后检索真正收敛，避免用三道题的旧预览代替新计划。
    preview = page.locator(".coach-plan-view")
    expect(preview.locator(".coach-pick")).to_have_count(1, timeout=15_000)
    start = page.get_by_role("button", name="开始训练", exact=True)
    expect(start).to_be_enabled()
    page.wait_for_timeout(1_000)
    shot("overview")
    method = page.get_by_text("检索过程与基线对比", exact=True)
    method.click()
    comparison = page.get_by_role("table", name="组卷检索对比")
    expect(comparison.get_by_role("rowheader", name="MMR")).to_be_visible()
    expect(comparison.get_by_role("rowheader", name="Top 30")).to_be_visible()
    comparison.scroll_into_view_if_needed()
    page.wait_for_timeout(1_400)
    method.click()
    page.wait_for_timeout(350)
    start.click()


def run(page: Page, shot: Callable[[str], None]) -> None:
    """在 Page 中作答、保存、刷新和交卷，使用 shot(str) 保存两张截图，无返回值。

    业务状态、草稿或维度不符抛 AssertionError；操作超时抛 TimeoutError，
    非数字评分可能抛 ValueError，截图回调异常原样传递。
    """
    plan_exam(page, shot)
    expect(page.get_by_role("heading", name="模拟实战", exact=True)).to_be_visible()
    prompt = page.locator(".coach-dialogue h2")
    expect(prompt).not_to_be_empty()
    page.wait_for_timeout(850)
    answer = page.get_by_label("你的回答", exact=True)
    # 训练题由实际题源生成；只有在问到数量时才引用 A 店合成商品中的两份指南。
    text = (
        "您好，远行服务包有两份使用指南，分别讲行前准备和途中使用。"
        "请问您最关心哪一部分？我可以先发清单，再陪您逐项核对。"
        if "几份" in prompt.inner_text() else
        "您好，第一次出行要准备的事情不少。方便告诉我出发日期和同行人数吗？"
        "我可以先发一份准备清单，再和您逐项核对需要的服务。"
    )
    # 一次输入完整草稿，避免逐字触发重排让慢速录制机的画面长时间停在输入框。
    answer.fill(text)
    page.wait_for_timeout(1_000)
    page.get_by_role("button", name="保存草稿").click()
    expect(page.get_by_text("草稿已保存", exact=True)).to_be_visible()
    page.wait_for_timeout(500)
    # 回读草稿后才交卷，排除答案仅保存在当前浏览器的问题。
    page.get_by_role("button", name="刷新答卷").click()
    expect(page.get_by_text("答卷已刷新", exact=True)).to_be_visible()
    expect(answer).to_have_value(text)
    page.get_by_role("button", name="交卷评分").click()
    page.wait_for_timeout(600)
    page.get_by_role("button", name="确认交卷", exact=True).click()
    expect(page.get_by_text("交卷成功，已完成评分", exact=True)).to_be_visible(timeout=30_000)
    expect(page.locator(".coach-answers").get_by_text(text, exact=True)).to_be_visible()
    scores = page.locator(".coach-score .bar-row b")
    expect(scores).to_have_count(5)
    values = [float(score) for score in scores.all_text_contents()]
    assert all(0 <= point <= 10 for point in values), "存在超出量表的评分"
    grade = float(page.locator(".coach-score .score").inner_text().split("/")[0])
    assert 0 <= grade <= 100 and abs(grade - 2 * sum(values)) <= 0.51, "总分与五维均分不符"
    page.keyboard.press("Home")
    page.wait_for_timeout(1_100)
    shot("result")
    page.get_by_text("查看评分依据", exact=True).click()
    reasons = page.locator(".coach-reasons > div p")
    expect(reasons).to_have_count(5)
    reasons.nth(2).scroll_into_view_if_needed()
    page.wait_for_timeout(1_900)
