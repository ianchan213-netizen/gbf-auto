"""Connect Raid Desk controls to one isolated CDP tab per run."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field

from gbf_runtime import Runtime
from raid_session import Options, Resting, Stalled, is_finder, run_session
from raid_vision import Unsafe, VerificationRequired, party_check, scan
from siete_session import SieteOptions

from . import browser, dual, finder, panel, siete, unclaimed, water
from .battle import full_turn, water_turn
from .entry import confirm_entry, dimensions, inspect_entry
from .limits import (
    BackupLimit,
    RoomFull,
    handle_full,
    handle_limit,
    has_limit,
    return_to_assist,
)
from .page import (
    ASSIST,
    PENDING,
    CancelSelection,
    Page,
    SafeStop,
    SupporterProblem,
    current_raid_ok,
    loading,
    supporter,
)


@dataclass(frozen=True)
class Config:
    game: Options | SieteOptions | panel.Current | None
    full: bool = False
    skip_cutin: bool = True
    cleanup: bool = False
    maximum: int = 0
    water_pbhl: bool = False
    tiered_pbhl: bool = False
    auto_resume: bool = False
    unclaimed_every: int = 2
    unclaimed_max: int = 20
    runtime: Runtime | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if not 0 <= self.unclaimed_every <= 50 or not 1 <= self.unclaimed_max <= 200:
            raise ValueError("结算间隔需为 0–50 场，单次上限需为 1–200 件")
        if self.tiered_pbhl and (
            not isinstance(self.game, Options)
            or self.game.profile.get("reference") != "pbhl"
            or self.game.profile.get("title") != finder.PBHL
            or self.game.profile.get("capacity") != 30
        ):
            raise ValueError("人数分档搜怪仅用于英文 30 人大巴")
        if self.water_pbhl and (
            not isinstance(self.game, Options)
            or self.game.profile.get("reference") != "pbhl"
            or self.game.fire
        ):
            raise ValueError("水大巴仅适用于英文大巴，不能同时核对火队")
        if not 0 <= self.maximum <= 9999:
            raise ValueError("场数上限应为 0–9999，0 表示不限")


def redetect(page, config, emit, *, target=None):
    """At most one F5 and one return to assist. No implicit entry confirmation."""
    before = page.state(recovery=True)
    if before["done"] or not before.get("epoch"):
        raise Unsafe("页面状态无法安全刷新")
    emit("未响应或连接异常 · 刷新一次")
    page.reload(before, recovery=True)
    for _ in range(40):
        page.sleep(0.5)
        state = page.state(recovery=True)
        if state["epoch"] != before["epoch"] and not loading(state):
            break
    else:
        raise Unsafe("刷新后仍无响应，停止重试")
    emit("返回救援列表，重新检测副本")
    page.navigate(ASSIST, recovery=True)
    if isinstance(config.game, panel.Current):
        if config.game.dual:
            dual.preview(dual.wait_list(page), emit)
            return
        panel.preview(panel.wait_list(page, target), config.game, emit)
        return
    for _ in range(40):
        page.sleep(0.5)
        state = page.state("list")
        if state["ok"] or state["url"] != ASSIST:
            continue
        if isinstance(config.game, SieteOptions):
            if siete.is_list(state):
                siete.preview(state, emit)
                return
        elif config.tiered_pbhl:
            if finder.on_list(state, True):
                finder.preview(state, emit, True)
                return
        elif is_finder(state["text"]):
            cards, _, _ = scan(page.frame(), config.game.profile, state["text"])
            if any(
                c.title == config.game.profile["title"]
                and c.capacity == config.game.profile["capacity"]
                for c in cards
            ):
                emit(f"大巴 · 重新检测到 {len(cards)} 行")
                return
    raise Unsafe("救援列表或副本未确认，未继续操作")


class Controller:
    def __init__(self, page, config, emit):
        self.page, self.config, self.emit = page, config, emit
        self.count = 0
        self.recovered = False

    def complete(self):
        self.page.pending_entry = False
        self.count += 1
        if self.config.runtime:
            self.config.runtime.stats(battles_done=self.count)
        self.recovered = False
        limit = self.config.maximum
        self.emit(f"已核实 {self.count} 场" + (f" / {limit}" if limit else ""))
        if limit and self.count >= limit:
            self.emit("已达本次场数上限，停止")
            return True
        return False

    def english_joined(self):
        if self.config.full and not self.config.water_pbhl:
            full_turn(self.page, self.emit, skip_cutin=self.config.skip_cutin)
        return self.complete()

    def clear_unclaimed(self, script):
        if script is not None:
            script.cleanup()
        else:
            unclaimed.clear(self.page, self.config.unclaimed_max, self.emit)
            self.page.navigate(ASSIST)

    def run(self):
        cfg = self.config
        dynamic = isinstance(cfg.game, panel.Current)
        rotating = dynamic and cfg.game.dual
        if dynamic:
            script = (dual.DualFinder if rotating else siete.CurrentFinder)(self.page, cfg, self.emit)
            self.page.runtime = cfg.runtime
            self.page.control_notice = self.emit
            if cfg.auto_resume:
                self.page.break_notice = self.emit
        elif isinstance(cfg.game, SieteOptions):
            script = siete.Siete(self.page, cfg, self.emit)
        else:
            script = None
        english = {}
        if cfg.water_pbhl:
            water.reference()
            english = {
                "verify_party": water.party,
                "wait_entry": lambda: water_turn(self.page, self.emit),
            }
        cleanup_due = script is not None and cfg.cleanup
        last_unclaimed_recovery = None
        while True:
            self.page.check()
            try:
                for _ in range(20):
                    initial = self.page.state()
                    if not loading(initial):
                        break
                    self.page.sleep(0.5)
                else:
                    raise Stalled("救援页面长时间没有响应")
                if initial["url"] == PENDING and last_unclaimed_recovery != self.count:
                    self.clear_unclaimed(script)
                    last_unclaimed_recovery = self.count
                    cleanup_due = False
                    continue
                if script is not None:
                    if dynamic:
                        script.prepare()
                        self.page.at_list()
                        if cfg.auto_resume:
                            self.page.scheduled_break()
                            # Never act on the pre-break snapshot or reset the
                            # pinned target, encounter counter or recovery budget.
                            if cleanup_due:
                                script.wait_list()
                    if cleanup_due:
                        if not dynamic:
                            initial = self.page.state("list")
                            if not siete.is_list(initial) or initial["ok"]:
                                raise Unsafe(
                                    "请先选中 Seofon (Impossible) 或 シエテＨＬ"
                                )
                        cleanup_due = False
                        script.cleanup()
                    if script.one():
                        if self.complete():
                            return
                        script.back()
                        cleanup_due = (
                            cfg.cleanup
                            and cfg.unclaimed_every > 0
                            and self.count % cfg.unclaimed_every == 0
                        )
                    elif rotating:
                        self.recovered = False
                    elif dynamic and self.recovered and not self.page.pending_entry:
                        # A working Finder can legitimately run for many rounds
                        # without a join. Do not reset on a reload alone.
                        current = script.wait_list()
                        if current.get("refresh") and script.target.only_filtered(
                            current, cfg.game.tiered
                        ):
                            self.recovered = False
                else:
                    run_session(
                        self.page,
                        cfg.game,
                        self.emit,
                        after_join=self.english_joined,
                        confirm_entry=confirm_entry,
                        select_room=finder.find_pbhl if cfg.tiered_pbhl else None,
                        **english,
                    )
                    return
            except CancelSelection:
                continue
            except unclaimed.UnclaimedLimit as exc:
                if last_unclaimed_recovery == self.count:
                    raise Unsafe("结算后仍提示未确认战斗上限，请手动检查") from exc
                self.page.pending_entry = False
                self.page.at_list()
                unclaimed.open_list(self.page, exc.state, self.emit)
                self.clear_unclaimed(script)
                last_unclaimed_recovery = self.count
                cleanup_due = False
                continue
            except RoomFull as exc:
                try:
                    handle_full(self.page, exc.state, self.emit)
                except BackupLimit:
                    bounds = cfg.game.max3_rest if script is not None else (175, 200)
                    handle_limit(self.page, bounds, self.emit)
                continue
            except BackupLimit:
                bounds = cfg.game.max3_rest if script is not None else (175, 200)
                handle_limit(self.page, bounds, self.emit)
                continue
            except (Stalled, TimeoutError) as exc:
                refused = isinstance(exc, SupporterProblem)
                if rotating and self.page.pending_entry:
                    raise Unsafe("参战已送出，未重复操作或刷新战斗") from exc
                if dynamic and not rotating and script.target is None and not refused:
                    raise Unsafe(
                        "还未确认 Finder 面板，请等待列表加载后重新开始"
                    ) from exc
                reason = str(exc) if isinstance(exc, Stalled) else "页面响应超时"
                if self.recovered:
                    raise Unsafe(f"恢复后再次异常 · {reason}") from exc
                self.recovered = True
                self.emit(reason)
                try:
                    if refused:
                        self.emit("选人页 · F5 刷新一次，不确认资源操作")
                        self.page.reload(exc.state, recovery=True)
                        return_to_assist(self.page, exc.state, refreshed=True)
                        if dynamic:
                            if not rotating and script.target is None:
                                raise Unsafe("已刷新，请先确认 Finder 面板再启动")
                            script.wait_list()
                    elif dynamic and not rotating:
                        redetect(self.page, cfg, self.emit, target=script.target)
                    else:
                        redetect(self.page, cfg, self.emit)
                except RoomFull as full:
                    handle_full(self.page, full.state, self.emit)
                    continue
                except BackupLimit:
                    handle_limit(
                        self.page,
                        cfg.game.max3_rest if script is not None else (175, 200),
                        self.emit,
                    )
                    continue
                if self.page.pending_entry:
                    raise Unsafe("参战结果不明，已复查列表，请手动确认，未重复参战")
                self.emit("列表复查通过，继续检测")


def work(kind, config, emit, stop, clock, inspect_image):
    if kind not in ("join", "preview", "watch"):
        raise ValueError("不支持的 CDP 操作")
    jp = isinstance(config.game, SieteOptions)
    dynamic = isinstance(config.game, panel.Current)

    def log(message):
        emit(message.replace("UI Automation", "CDP 页面文字"))

    with closing(browser.connect(stop)) as tab:
        page = Page(
            tab,
            stop,
            clock,
            siete=jp or dynamic or kind == "watch",
            readonly=kind != "join",
        )
        page.runtime = config.runtime if kind == "join" else None
        page.control_notice = log
        if kind == "watch":
            emit("正在监测专用 Chrome 验证提示 · 按 F8 停止")
            while not stop.is_set():
                page.read()
                page.frame()
                page.sleep(3)
            return
        if kind == "preview":
            log("專用 Chrome · 已連線")
            current = page.state()
            if unclaimed.has_notice(current) or current["url"] == PENDING:
                log("未确认战斗 · 只读检查未点击")
                return
            if has_limit(current):
                log("已达三场救援上限 · 只读检查未点击")
                return
            if dynamic and not supporter(current):
                if config.game.dual:
                    dual.preview(page.state("dual"), log)
                    return
                panel.preview(page.state("panel"), config.game, log)
                return
            if (jp or dynamic) and supporter(current):
                image = page.frame()
                log(f"参战页只读检查 · {dimensions(current, image)}")
                if current_raid_ok(current):
                    log("参战页 · 网页 OK 核对通过，沿用当前队伍 · 未点击")
                    return
                _, _, controls = inspect_entry(
                    current, image, lambda im: party_check(im, False), seofon=True
                )
                method = "网页及双按钮图像" if controls else "编成框及双按钮图像"
                log(f"参战页 · {method}核对通过 · 未点击")
                return
            if jp:
                siete.preview(page.state("list"), log)
            elif config.tiered_pbhl and finder.on_list(
                state := page.state("list"), True
            ):
                finder.preview(state, log, True)
            else:
                text = page.read()
                for line in inspect_image(page.frame(), config.game, text):
                    log(line)
            return
        try:
            Controller(page, config, log).run()
        except SafeStop as exc:
            log(str(exc))
        except Resting:
            raise
        except Exception as exc:
            if isinstance(exc, VerificationRequired) or not stop.is_set():
                from gbf_cdp import stop_and_capture

                if isinstance(exc, VerificationRequired):
                    event = "captcha"
                elif isinstance(exc, (ConnectionError, OSError)):
                    event = "disconnect"
                else:
                    event = "error"
                stop_and_capture(str(exc), kind=event, tab=tab)
            raise
