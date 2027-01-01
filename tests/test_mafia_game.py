import unittest
from types import SimpleNamespace as S
from unittest.mock import AsyncMock, patch
import mafia_game as m


def fixture(roles):
    return m.Game(10, 1, {i: m.Player(i, f"P{i}", role) for i, role in enumerate(roles, 1)}, phase="밤")


def run(coroutine):
    try:
        coroutine.send(None)
    except StopIteration:
        return
    raise AssertionError("Unexpected asynchronous work")


class MafiaTests(unittest.TestCase):
    def setUp(self):
        rolls = patch.object(m.random, "randint", return_value=1)
        rolls.start()
        self.addCleanup(rolls.stop)
        self.addCleanup(m.sessions.clear)
        announcements = patch.object(m, "announce_discussion", AsyncMock())
        self.announcements = announcements.start()
        self.addCleanup(announcements.stop)
        timers = patch.object(m, "set_phase_timer")
        timers.start()
        self.addCleanup(timers.stop)

    def test_end_button_requires_private_confirmation_and_cancel_keeps_game(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        m.sessions[10] = game
        panel = m.GameView(game)
        interaction = S(user=S(id=1), response=S(send_message=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock()))
        run(panel.callback_for("게임 종료")(interaction))
        prompt = interaction.response.send_message.await_args
        self.assertTrue(prompt.kwargs["ephemeral"])
        self.assertEqual(game.phase, "밤")
        view = prompt.kwargs["view"]
        run(view.cancel.callback(interaction))
        run(view.confirm.callback(interaction))
        self.assertEqual(game.phase, "밤")
        self.assertIs(m.sessions[10], game)
        run(panel.callback_for("게임 종료")(interaction))
        view = interaction.response.send_message.await_args.kwargs["view"]
        with patch.object(m, "refresh", AsyncMock()) as refresh:
            run(view.confirm.callback(interaction))
            refresh.assert_awaited_once_with(game, repost=True)
        self.assertEqual(game.phase, "종료")
        self.assertNotIn(10, m.sessions)

    def test_only_owner_can_confirm_and_old_prompt_cannot_end_new_phase(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        m.sessions[10] = game
        view = m.EndGameView(game)
        interaction = S(user=S(id=2), response=S(send_message=AsyncMock(), edit_message=AsyncMock()))
        run(view.confirm.callback(interaction))
        self.assertEqual(game.phase, "밤")
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        interaction.user.id = 1
        game.revision += 1
        game.phase = "토론"
        run(view.confirm.callback(interaction))
        self.assertEqual(game.phase, "토론")
        self.assertIs(m.sessions[10], game)
        self.assertIsNone(interaction.response.edit_message.await_args.kwargs["view"])

    def test_all_supported_player_counts_have_required_roles(self):
        for count in range(4, 8):
            game = fixture([""] * count)
            game.start()
            roles = [p.role for p in game.alive()]
            self.assertEqual(roles.count("마피아"), 1)
            self.assertEqual(roles.count("경찰"), 1)
            self.assertEqual(roles.count("의사"), 1)
            self.assertEqual(sum(role in m.MAFIA for role in roles), 2 if count >= 6 else 1)
            self.assertTrue(all(role in m.DESCRIPTIONS for role in roles))
            self.assertEqual(len(set(roles)), count)

    def test_spy_investigation_and_dead_reporter_publication(self):
        game = fixture(["스파이", "경찰", "기자", "의사", "마피아", "탐정"])
        game.day = 2
        game.actions = {1: None, 2: 1, 3: 1, 4: 4, 5: None, 6: 2}
        game.attacks = {5: 3}
        game.resolve_night()
        self.assertIn("시민팀", game.players[2].inbox[-1])
        self.assertFalse(game.players[3].alive)
        self.assertTrue(game.players[3].used)
        self.assertTrue(any("스파이" in line for line in game.news))
        self.assertIn("P1", game.players[6].inbox[-1])

    def test_reporter_waits_first_night_even_if_target_is_submitted(self):
        game = fixture(["마피아", "경찰", "의사", "기자"])
        game.prepare_night()
        with patch.object(m.random, "choice") as draw:
            game.assign_random_night_targets()
            draw.assert_not_called()
        game.actions[4] = 1
        game.resolve_night()
        self.assertFalse(game.players[4].used)
        self.assertNotIn(4, game.night_history)
        self.assertFalse(any("【기사】" in line for line in game.news))
        self.assertFalse(game.players[4].inbox)

    def test_reporter_penalty_decreases_until_first_publication(self):
        game = fixture(["마피아", "경찰", "의사", "기자"])
        reporter = game.players[4]
        for day, rolls in [(2, [1, 2, 51]), (3, [99, 1]), (4, [50])]:
            game.begin_next_night()
            self.assertEqual(game.day, day)
            self.assertTrue(game.needs_night_action(reporter))
            with patch.object(m.random, "randint", side_effect=rolls) as dice:
                game.assign_random_night_targets()
                game.resolve_night()
            self.assertEqual(dice.call_count, len(rolls))
            self.assertEqual(reporter.used, day == 4)
            self.assertEqual(any("【기사】" in line for line in game.news), day == 4)
            if day < 4:
                self.assertIn(f"패널티 {4-day}개", reporter.inbox[-2])
                self.assertIn(f"→ {max(rolls)}", reporter.inbox[-2])
        game.begin_next_night()
        self.assertFalse(game.needs_night_action(reporter))

    def test_hacker_blocks_protection_and_investigation(self):
        game = fixture(["해커", "경찰", "의사", "마피아", "탐정", "기자"])
        game.actions = {1: 3, 2: 1, 3: 2}
        game.attacks = {4: 2}
        game.resolve_night()
        self.assertFalse(game.players[2].alive)
        self.assertIn("방해", game.players[3].inbox[-1])
        game = fixture(["해커", "경찰", "의사", "마피아", "탐정", "기자"])
        game.actions = {1: 2, 2: 1}
        game.resolve_night()
        self.assertIn("시민팀", game.players[2].inbox[-1])
        self.assertFalse(any("방해" in line for line in game.players[2].inbox))

    def test_soldier_survives_once_doctor_protects_and_ties_skip(self):
        game = fixture(["마피아", "의사", "군인", "경찰", "기자", "탐정"])
        game.attacks = {1: 3}
        game.resolve_night()
        self.assertTrue(game.players[3].alive)
        game.resolve_night()
        self.assertFalse(game.players[3].alive)
        game.attacks = {1: 4}
        game.actions = {2: 4}
        game.resolve_night()
        self.assertTrue(game.players[4].alive)
        self.assertIsNone(m.unique_most_voted([2, 3]))
        game.votes = {1: 1, 2: 1}
        game.resolve_vote()
        self.assertEqual(game.phase, "최후변론")
        game.execution_votes = {p.player_id: True for p in game.alive() if p.player_id != game.nominee}
        game.resolve_execution()
        self.assertEqual(game.phase, "종료")
        self.assertIn("시민 진영 승리!", game.news)

    def test_public_controls_phase_flow_and_stale_click(self):
        game = fixture(["마피아", "경찰", "의사", "탐정", "군인", "기자"])
        m.sessions[10] = game
        game.message = S(edit=AsyncMock())
        interaction = S(user=S(id=1), response=S(defer=AsyncMock(), send_message=AsyncMock()))
        view = m.GameView(game)
        with patch.object(m, "refresh", AsyncMock()):
            run(view.callback_for("다음 단계")(interaction))
            self.assertEqual(game.phase, "밤")
            for player in game.alive():
                game.actions[player.player_id] = None
            game.attacks = {1: None}
            run(m.advance_if_ready(game))
            self.assertEqual(game.phase, "토론")
            run(view.callback_for("토론 마치기")(interaction))
            self.assertEqual(game.phase, "토론")
            game.players[1].owner_id = game.players[2].owner_id = 1
            for player in game.alive():
                player.owner_id = 1
            view = m.GameView(game)
            run(view.callback_for("토론 단축")(interaction))
            self.assertEqual(game.phase, "투표")
            game.votes = {p.player_id: None for p in game.alive()}
            run(m.advance_if_ready(game))
            self.assertEqual((game.phase, game.day), ("밤", 2))
            self.assertEqual(game.actions, {1: None})
            self.assertFalse(game.attacks)

    def test_one_owner_controls_multiple_independent_characters(self):
        game = fixture(["마피아", "경찰", "의사", "해커"])
        game.players[4].connected_day = 1
        m.sessions[10] = game
        for player in game.players.values():
            player.owner_id = 99
        game.players[4].owner_id = 100
        interaction = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()),
                        edit_original_response=AsyncMock())
        with patch.object(m, "refresh", AsyncMock()):
            for actor, target, kind in [(1, 4, "attack"), (2, 1, "action"), (3, 2, "action")]:
                select = m.TargetSelect(game, actor, kind)
                select.game, select.player_id, select.kind = game, actor, kind
                select.revision, select._values = game.revision, [str(target)]
                run(select.callback(interaction))
            self.assertEqual(game.attacks, {1: 4})
            self.assertEqual(game.actions, {2: 1, 3: 2})
            select.player_id = 4
            run(select.callback(interaction))
            self.assertNotIn(4, game.actions)
            self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])
            panel = object.__new__(m.GameView)
            panel.game, panel.revision = game, game.revision
            run(panel.callback_for("내 역할 / 결과", 2)(interaction))
            self.assertIn("P2", interaction.response.send_message.call_args.args[0])
            self.assertNotIn("경찰", interaction.response.send_message.call_args.args[0])
            run(panel.callback_for("내 역할 / 결과", 4)(interaction))
            self.assertNotIn("해커", interaction.response.send_message.call_args.args[0])
        m.sessions.clear()

    def test_character_registration_is_per_character_and_checks_duplicates(self):
        game = m.Game(10, 99)
        m.sessions[10] = game
        choices = [("sheet|하나", "시트 | 하나"), ("sheet|둘", "시트 | 둘")]
        interaction = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()),
                        edit_original_response=AsyncMock(), delete_original_response=AsyncMock())
        select = m.CharacterJoinSelect(game, 99, choices, 0)
        select.game, select.owner_id, select.choices = game, 99, choices
        outsider = S(user=S(id=100), response=S(send_message=AsyncMock()))
        run(select.callback(outsider))
        self.assertFalse(game.players)
        self.assertTrue(outsider.response.send_message.call_args.kwargs["ephemeral"])
        with patch.object(m, "character_registry", S(get_character_choices_for_user=AsyncMock(return_value=choices))), patch.object(m, "refresh", AsyncMock()):
            for index in (0, 1, 0):
                select._values = [str(index)]
                run(select.callback(interaction))
            self.assertEqual(interaction.delete_original_response.await_count, 2)
            self.assertEqual(len(game.players), 2)
            self.assertEqual({p.owner_id for p in game.players.values()}, {99})
            self.assertEqual(len({p.player_id for p in game.players.values()}), 2)
            game.phase = "밤"
            select._values = ["1"]
            run(select.callback(interaction))
            self.assertEqual(len(game.players), 2)
        m.sessions.clear()

    def test_participation_posts_private_picker_and_reports_lookup_errors(self):
        game = m.Game(10, 99)
        m.sessions[10] = game
        panel = object.__new__(m.GameView)
        panel.game, panel.revision = game, 0
        picker_message = S(edit=AsyncMock())
        interaction = S(user=S(id=99), response=S(defer=AsyncMock()),
                        followup=S(send=AsyncMock(return_value=picker_message)))
        async def immediate(awaitable, timeout):
            self.assertFalse(game.lock.locked())
            return await awaitable
        choices = [("sheet|one", "one")]
        with patch.object(m.asyncio, "wait_for", immediate), patch.object(m, "CharacterJoinView", return_value="picker"), patch.object(m, "character_registry", S(get_character_choices_for_user=AsyncMock(return_value=choices))):
            run(panel.callback_for("참여")(interaction))
            self.assertEqual(picker_message.edit.call_args.kwargs["view"], "picker")
            self.assertTrue(interaction.followup.send.call_args.kwargs["ephemeral"])
            self.assertTrue(interaction.followup.send.call_args.kwargs["wait"])
            self.assertEqual(len(game.players), 0)
        with patch.object(m.asyncio, "wait_for", immediate), patch.object(m, "character_registry", S(get_character_choices_for_user=AsyncMock(side_effect=TimeoutError))):
            run(panel.callback_for("참여")(interaction))
            self.assertIsNone(picker_message.edit.call_args.kwargs["view"])
            self.assertIn("불러오지 못", picker_message.edit.call_args.kwargs["content"])
        with patch.object(m.asyncio, "wait_for", immediate), patch.object(m, "character_registry", S(get_character_choices_for_user=AsyncMock(return_value=[]))):
            run(panel.callback_for("참여")(interaction))
            self.assertIn("참가할 캐릭터가 없", picker_message.edit.call_args.kwargs["content"])
        m.sessions.clear()

    def test_skill_rates_and_mafia_attack_bonus(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        for value, expected in [(0, 70), (20, 82), (50, 90), (80, 90), (100, 90), (150, 90)]:
            game.players[1].skill_values = {"사격 | 권총": value, "사격 | 라/산": 0}
            self.assertEqual(game.success_rate(game.players[1], attack=True), expected)
        game.players[1].skill_values = {"사격 | 권총": 40, "사격 | 라/산": 80}
        self.assertEqual(game.success_rate(game.players[1], attack=True), 90)
        game.players[3].skill_values = {"응급처치": 30, "의료": 70}
        self.assertEqual(game.success_rate(game.players[3]), 90)
        game.players[2].skill_values = {"과학 | 수사과학": 80, "추적": 20, "관찰력": 50}
        self.assertEqual(game.success_rate(game.players[2]), 90)
        with patch.object(m.random, "randint", return_value=91):
            self.assertFalse(game.check(game.players[2]))

    def test_contact_is_hidden_until_success_and_starts_next_night(self):
        game = fixture(["마피아", "스파이", "의사", "경찰", "군인", "탐정"])
        self.assertFalse(game.team_access(game.players[2]))
        self.assertFalse(game.can_attack(game.players[2]))
        options = m.TargetSelect(game, 1, "attack").options
        self.assertIn("2", [o.value for o in options])
        game.actions = {2: 1}
        game.contact_attempts = {2}
        game.resolve_night()
        self.assertEqual(game.players[2].connected_day, 2)
        self.assertIn("스파이", game.players[1].inbox[-1])
        self.assertFalse(game.team_access(game.players[2]))
        game.day, game.phase = 2, "밤"
        self.assertTrue(game.team_access(game.players[2]))
        self.assertTrue(game.can_attack(game.players[2]))
        self.assertNotIn("2", [o.value for o in m.TargetSelect(game, 1, "attack").options])
        game.attacks = {1: 3, 2: 4}
        game.actions.clear()
        game.resolve_night()
        self.assertFalse(game.players[3].alive)
        self.assertFalse(game.players[4].alive)

    def test_hacker_guarantees_only_mafia_roll_and_protection_still_works(self):
        game = fixture(["마피아", "해커", "의사", "군인", "경찰", "탐정"])
        game.players[2].connected_day = 1
        game.attacks = {1: 5}
        with patch.object(m.random, "randint", return_value=100):
            game.resolve_night()
        self.assertFalse(game.players[5].alive)
        self.assertTrue(any("자동 성공" in item for item in game.players[1].inbox))
        game = fixture(["마피아", "해커", "의사", "군인", "경찰", "탐정"])
        game.players[2].connected_day = 1
        game.actions = {3: 5}
        game.attacks = {1: 5}
        game.resolve_night()
        self.assertTrue(game.players[5].alive)

    def test_team_chat_private_access_modal_broadcast_and_morning_closure(self):
        game = fixture(["마피아", "스파이", "해커", "경찰", "의사", "군인"])
        m.sessions[10] = game
        for player in game.players.values():
            player.owner_id = player.player_id + 100
        game.players[2].connected_day = 1
        windows = [S(edit=AsyncMock(), delete=AsyncMock()) for _ in range(2)]
        def interaction(actor, window):
            return S(user=S(id=game.players[actor].owner_id),
                     response=S(defer=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock()),
                     followup=S(send=AsyncMock(return_value=window)),
                     edit_original_response=AsyncMock())
        first, second = interaction(1, windows[0]), interaction(2, windows[1])
        panel = m.GameView(game)
        run(panel.callback_for("팀 대화", 1)(first))
        run(m.open_team_chat(second, game, 2))
        self.assertTrue(first.followup.send.call_args.kwargs["ephemeral"])
        self.assertEqual(len(game.team_windows), 2)
        outsider = interaction(3, S(edit=AsyncMock()))
        run(m.open_team_chat(outsider, game, 3))
        self.assertEqual(len(game.team_windows), 2)
        self.assertNotIn("view", outsider.followup.send.call_args.kwargs)
        chat_view = first.followup.send.call_args.kwargs["view"]
        run(chat_view.write.callback(first))
        modal = first.response.send_modal.call_args.args[0]
        modal.text._value = "이번에는 P4를 노릴게."
        run(modal.on_submit(first))
        for receiver in (first, second):
            text = receiver.followup.send.call_args.args[0]
            self.assertIn("P1", text)
            self.assertIn("P4", text)
            self.assertTrue(receiver.followup.send.call_args.kwargs["ephemeral"])
        for window in windows:
            window.delete.assert_awaited_once()
        self.assertEqual(game.team_messages[1], [(1, "이번에는 P4를 노릴게.")])
        run(modal.on_submit(outsider))
        self.assertEqual(len(game.team_messages[1]), 1)
        game.phase = "토론"
        run(m.update_team_windows(game))
        self.assertFalse(game.team_windows)
        self.assertTrue(all(window.edit.call_args.kwargs["view"] is None for window in windows))
        run(modal.on_submit(first))
        self.assertEqual(len(game.team_messages[1]), 1)
        game.phase, game.day = "밤", 2
        self.assertFalse(m.chat_allowed(game, first.user.id, 1, 1))

    def test_expired_chat_window_does_not_stop_other_updates(self):
        game = fixture(["마피아", "스파이", "경찰", "의사"])
        m.sessions[10] = game
        game.players[2].connected_day = 1
        stale = S(edit=AsyncMock(side_effect=OSError))
        live = S(edit=AsyncMock())
        game.team_windows = {1: (1, stale), 2: (1, live)}
        run(m.update_team_windows(game))
        self.assertNotIn(1, game.team_windows)
        self.assertIn(2, game.team_windows)
        live.edit.assert_awaited_once()

    def test_public_panel_has_only_generic_actions_and_private_buttons_match_roles(self):
        game = fixture(["마피아", "경찰", "의사", "스파이", "해커", "군인"])
        m.sessions[10] = game
        panel = m.GameView(game)
        self.assertEqual([b.label for b in panel.children], ["내 단서 / 결과", "행동", "게임 종료"])
        self.assertNotIn("공격 선택", game.render())
        mafia = m.CharacterActionView(panel, game.players[1]).children
        citizen = m.CharacterActionView(panel, game.players[2]).children
        spy = m.CharacterActionView(panel, game.players[4]).children
        hacker = m.CharacterActionView(panel, game.players[5]).children
        self.assertEqual(len(mafia), 1)
        self.assertIsInstance(mafia[0], m.TargetSelect)
        self.assertEqual(mafia[0].kind, "hidden")
        self.assertEqual(len(citizen), 1)
        self.assertIsInstance(citizen[0], m.TargetSelect)
        self.assertEqual(citizen[0].kind, "hidden")
        self.assertFalse(spy)
        self.assertFalse(hacker)
        game.players[4].connected_day = 1
        self.assertEqual(m.CharacterActionView(panel, game.players[4]).children[0].kind, "hidden")
        self.assertIn("팀 대화", [getattr(b, "label", None) for b in m.CharacterActionView(panel, game.players[1]).children])
        self.assertIn("팀 대화", [getattr(b, "label", None) for b in m.CharacterActionView(panel, game.players[4]).children])
        game.players[4].alive = False
        self.assertEqual(m.CharacterActionView(panel, game.players[1]).children[0].kind, "hidden")
        game.players[4].alive = True
        game.phase = "투표"
        self.assertEqual(m.CharacterActionView(panel, game.players[1]).children[0].kind, "vote")

    def test_role_summary_and_action_cards_include_all_owned_characters_privately(self):
        game = fixture(["마피아", "경찰", "의사", "기자"])
        m.sessions[10] = game
        game.players[1].owner_id = game.players[2].owner_id = 99
        game.players[3].owner_id = game.players[4].owner_id = 100
        panel = m.GameView(game)
        interaction = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()),
                        followup=S(send=AsyncMock()))
        run(panel.callback_for("내 역할 / 결과")(interaction))
        messages = interaction.followup.send.call_args_list
        summary = "".join(call.args[0] for call in messages)
        self.assertIn("P1", summary)
        self.assertIn("P2", summary)
        self.assertNotIn("P3", summary)
        self.assertTrue(all(call.kwargs["ephemeral"] for call in messages))
        self.assertTrue(all(len(call.args[0]) <= 1900 for call in messages))
        interaction.followup.send.reset_mock()
        run(panel.callback_for("행동")(interaction))
        self.assertEqual(interaction.followup.send.await_count, 2)
        self.assertTrue(all(call.kwargs["ephemeral"] for call in interaction.followup.send.call_args_list))
        cards = interaction.followup.send.call_args_list
        self.assertEqual(cards[0].kwargs["view"].children[0].kind, "hidden")
        self.assertNotIn("마피아 공격", [getattr(b, "label", None) for b in cards[1].kwargs["view"].children])
        game.revision += 1
        run(cards[0].kwargs["view"].interaction_check(interaction))
        self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])

    def test_phase_repost_sends_new_panel_before_deleting_old(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        events = []
        new = S()
        deletion = S(delete=AsyncMock(side_effect=lambda: events.append("delete")))
        channel = S(send=AsyncMock(side_effect=lambda **kwargs: events.append("send") or new),
                    get_partial_message=lambda message_id: deletion)
        previous = S(channel=channel, id=22, edit=AsyncMock())
        game.message = previous
        run(m.refresh(game, repost=True))
        self.assertIs(game.message, new)
        self.assertEqual(events, ["send", "delete"])
        self.assertIsInstance(channel.send.call_args.kwargs["view"], m.GameView)
        channel.send = AsyncMock(side_effect=OSError)
        game.message = previous
        run(m.refresh(game, repost=True))
        self.assertIs(game.message, previous)
        previous.edit.assert_awaited_once()

    def test_reselect_in_same_private_view_until_last_submission(self):
        for phase, kind in (("밤", "hidden"), ("투표", "vote")):
            game = fixture(["마피아", "경찰", "의사", "군인"])
            m.sessions[10] = game
            game.phase = phase
            game.night_selections = {}
            game.prepare_night()
            game.players[1].owner_id = 99
            panel = m.GameView(game)
            interaction = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()),
                            edit_original_response=AsyncMock(), followup=S(send=AsyncMock()))
            view = m.CharacterActionView(panel, game.players[1])
            select = view.children[0]
            self.assertEqual(select.kind, kind)
            for value in ("2", "skip", "3"):
                select._values = [value]
                run(select.callback(interaction))
                self.assertIs(interaction.edit_original_response.await_args.kwargs["view"], view)
                reopened = m.CharacterActionView(panel, game.players[1]).children[0]
                for picker in (select, reopened):
                    self.assertEqual([o.value for o in picker.options if o.default], [value])
                choices = game.attacks if phase == "밤" else game.votes
                self.assertEqual(choices, {1: None if value == "skip" else int(value)})
            if phase == "밤":
                game.choose_night_target(2, None)
                game.choose_night_target(3, None)
            else:
                game.votes.update({2: None, 3: None, 4: None})
            with patch.object(m.random, "choice", return_value=2):
                run(m.advance_if_ready(game))
            self.assertNotEqual(game.phase, phase)
            select._values = ["2"]
            run(select.callback(interaction))
            interaction.response.send_message.assert_awaited_once()
            self.assertEqual(choices[1], 3)
            if phase == "밤":
                self.assertFalse(game.players[3].alive)
            else:
                self.assertEqual(game.nominee, 3)

    def test_last_required_selection_advances_once_and_passive_roles_do_not_wait(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        m.sessions[10] = game
        for p in game.players.values():
            p.owner_id = 99
        game.prepare_night()
        self.assertEqual(game.actions, {1: None})
        interaction = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()),
                        edit_original_response=AsyncMock(), followup=S(send=AsyncMock()))
        with patch.object(m, "refresh", AsyncMock()) as refresh:
            for actor, kind in [(2, "action"), (3, "action")]:
                select = m.TargetSelect(game, actor, kind)
                select._values = ["skip"]
                run(select.callback(interaction))
                self.assertEqual(game.phase, "밤")
            select = m.TargetSelect(game, 1, "attack")
            select._values = ["skip"]
            run(select.callback(interaction))
            self.assertEqual(game.phase, "토론")
            self.assertIsNone(interaction.edit_original_response.await_args.kwargs["view"])
            revision = game.revision
            run(select.callback(interaction))
            self.assertEqual(game.revision, revision)
            self.assertTrue(refresh.call_args.kwargs["repost"])
            self.assertNotIn("토론 마치기", [b.label for b in m.GameView(fixture(["군인"])).children])

    def test_timer_warns_at_thirty_seconds_and_expires_night(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        m.sessions[10] = game
        game.deadline = 120
        game.message = S(channel=S(send=AsyncMock()))
        clock = [0]
        async def sleep(seconds):
            clock[0] += seconds
        with patch.object(m.time, "time", side_effect=lambda: clock[0]), patch.object(m.asyncio, "sleep", sleep), patch.object(m, "refresh", AsyncMock()), patch.object(m.random, "choice", side_effect=lambda items: items[0]):
            run(m.phase_clock(game, game.revision))
        self.assertEqual(clock[0], 120)
        self.assertIn("30초", game.message.channel.send.call_args.args[0])
        self.assertEqual(game.phase, "토론")
        self.assertEqual(game.actions, {1: None, 2: 1, 3: 1, 4: 1})
        self.assertEqual(game.attacks, {1: 2})

    def test_discussion_and_vote_deadlines_and_stale_timer(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        m.sessions[10] = game
        game.phase = "토론"
        with patch.object(m, "refresh", AsyncMock()):
            run(m.finish_phase(game, expired=True))
            self.assertEqual(game.phase, "투표")
            game.votes = {1: 2}
            run(m.finish_phase(game, expired=True))
            self.assertTrue(game.players[2].alive)
            self.assertEqual(game.phase, "최후변론")
            run(m.finish_phase(game, expired=True))
            self.assertEqual(game.phase, "처형 투표")
            game.execution_votes = {1: True, 3: True, 4: False}
            run(m.finish_phase(game, expired=True))
            self.assertFalse(game.players[2].alive)
            self.assertEqual(game.day, 2)
        game.message = S(channel=S(send=AsyncMock()))
        game.deadline = 10
        async def sleep(_seconds):
            pass
        with patch.object(m.asyncio, "sleep", sleep):
            run(m.phase_clock(game, game.revision - 1))
        game.message.channel.send.assert_not_called()

    def test_timeout_randomizes_missing_targets_but_preserves_explicit_skips(self):
        game = fixture(["마피아", "경찰", "의사", "스파이", "해커", "군인"])
        game.actions = {2: None}
        game.attacks = {1: None}
        with patch.object(m.random, "choice", side_effect=lambda items: items[-1]):
            game.fill_missing_night_choices()
        self.assertIsNone(game.actions[2])
        self.assertIsNone(game.attacks[1])
        self.assertIsNotNone(game.actions[3])
        self.assertNotIn(4, game.actions)
        self.assertNotIn(5, game.actions)
        self.assertNotIn(6, game.actions)
        game.assign_random_night_targets()
        self.assertIsNotNone(game.actions[4])
        self.assertIsNotNone(game.actions[5])
        self.assertIsNotNone(game.actions[6])
        self.assertNotIn("시간 초과", game.players[6].inbox[-1])
        self.assertTrue(game.all_choices_ready())
        self.assertFalse(game.players[2].inbox)
        self.assertIn("자동", game.players[3].inbox[-1])
        counts = {p.player_id: len(p.inbox) for p in game.alive()}
        game.fill_missing_night_choices()
        self.assertEqual(counts, {p.player_id: len(p.inbox) for p in game.alive()})

    def test_automatic_attack_excludes_known_allies_and_doctor_can_protect_self(self):
        game = fixture(["마피아", "스파이", "의사", "경찰"])
        game.players[2].connected_day = 1
        self.assertEqual(m.target_candidates(game, 1, "attack"), [3, 4])
        self.assertIn(3, m.target_candidates(game, 3, "action"))
        self.assertNotIn(4, m.target_candidates(game, 4, "action"))
        with patch.object(m.random, "choice", side_effect=lambda items: items[0]):
            game.fill_missing_night_choices()
        self.assertEqual(game.attacks, {1: 3, 2: 3})



    def test_day_uses_normal_chat_and_unanimous_extension_counts_users_once(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase, game.deadline = "토론", 1000
        m.sessions[10] = game
        game.players[1].owner_id = game.players[2].owner_id = 99
        game.players[3].owner_id = game.players[4].owner_id = 100
        def interaction(uid):
            return S(user=S(id=uid), response=S(defer=AsyncMock(), send_message=AsyncMock()))
        panel = m.GameView(game)
        self.assertFalse(next(b for b in panel.children if b.label == "행동").disabled)
        self.assertFalse(hasattr(m, "DayMessageModal"))
        with patch.object(m, "refresh", AsyncMock()), patch.object(m.time, "time", return_value=100):
            run(panel.callback_for("토론 연장")(interaction(99)))
            self.assertEqual(game.discussion_votes, {99: True})
            self.assertIn("토론 연장", self.announcements.call_args.args[2])
            self.assertIn("신청", self.announcements.call_args.args[2])
            self.assertEqual(game.deadline, 1000)
            vote_panel = m.GameView(game)
            run(vote_panel.callback_for("찬성")(interaction(100)))
            self.assertIsNone(game.discussion_votes)
            self.assertEqual(game.deadline, 1300)
            self.assertEqual(game.extension_seconds, 300)
            self.assertIn("5분 연장", self.announcements.call_args.args[2])
            m.set_phase_timer.assert_called_once_with(game, deadline=1300)
            self.assertIn("전원 찬성", game.render())

    def test_extension_veto_stale_poll_and_spectator(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase, game.deadline = "토론", 1000
        for actor, p in game.players.items():
            p.owner_id = actor
        m.sessions[10] = game
        def interaction(uid):
            return S(user=S(id=uid), response=S(defer=AsyncMock(), send_message=AsyncMock()))
        with patch.object(m, "refresh", AsyncMock()), patch.object(m.time, "time", return_value=100):
            outsider = interaction(99)
            run(m.GameView(game).callback_for("토론 연장")(outsider))
            self.assertIsNone(game.discussion_votes)
            run(m.GameView(game).callback_for("토론 연장")(interaction(1)))
            first_poll = m.GameView(game)
            run(first_poll.callback_for("반대")(interaction(2)))
            self.assertIsNone(game.discussion_votes)
            self.assertEqual(game.deadline, 1000)
            run(m.GameView(game).callback_for("토론 연장")(interaction(1)))
            run(first_poll.callback_for("찬성")(interaction(2)))
            self.assertEqual(game.discussion_votes, {1: True})
            run(m.finish_phase(game))
            self.assertEqual(game.phase, "투표")
            self.assertIsNone(game.discussion_votes)


    def test_night_results_are_grouped_by_owner_and_only_include_current_night(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.players[1].owner_id = game.players[2].owner_id = 99
        game.players[3].owner_id = game.players[4].owner_id = 100
        for p in game.alive():
            p.inbox.append("지난 밤에 있었던 일")
        game.prepare_night()
        first, second = S(followup=S(send=AsyncMock())), S(followup=S(send=AsyncMock()))
        game.private_recipients = {99: first, 100: second}
        game.actions = {1: None, 2: 1, 3: 3, 4: None}
        game.attacks = {1: 3}
        game.resolve_night()
        run(m.send_night_results(game))
        text = "".join(call.args[0] for call in first.followup.send.call_args_list)
        self.assertIn("P1", text)
        self.assertIn("P2", text)
        self.assertIn("능력 대상", text)
        self.assertNotIn("지난 밤", text)
        self.assertNotIn("P4", text)
        self.assertIn("보호에 막혔", text)
        self.assertTrue(all(call.kwargs["ephemeral"] for call in first.followup.send.call_args_list))
        self.assertTrue(all(len(call.args[0]) <= 1900 for call in first.followup.send.call_args_list))
        own_text = "".join(call.args[0] for call in second.followup.send.call_args_list)
        self.assertIn("P4", own_text)
        self.assertNotIn("조사 결과", own_text)

    def test_failed_night_alert_updates_only_private_selection(self):
        for private in (True, False):
            game = fixture(["마피아", "경찰", "의사", "군인"])
            m.sessions[10] = game
            game.players[1].owner_id = 99
            game.night_selections = {}
            game.prepare_night()
            interaction = S(user=S(id=99), response=S(defer=AsyncMock()),
                            message=S(flags=S(ephemeral=private)), edit_original_response=AsyncMock())
            select = m.TargetSelect(game, 1, "hidden")
            select._values = ["2"]
            run(select.callback(interaction))
            interaction.edit_original_response.reset_mock()
            game.private_recipients[99] = S(followup=S(send=AsyncMock(side_effect=OSError)))
            with patch.object(m.random, "randint", return_value=100):
                run(m.finish_phase(game, expired=True))
            if private:
                interaction.edit_original_response.assert_awaited_once()
                content = interaction.edit_original_response.await_args.kwargs["content"]
                self.assertIn("공격이 빗나갔어요.", content)
                self.assertIn("선택 대상 · P2", content)
                self.assertNotIn("조사 결과", content)
            else:
                interaction.edit_original_response.assert_not_awaited()
            self.assertFalse(game.night_confirmations)

    def test_expired_private_notification_does_not_block_other_players(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.prepare_night()
        for index, p in game.players.items():
            p.owner_id = index
        bad = S(followup=S(send=AsyncMock(side_effect=OSError)))
        good = S(followup=S(send=AsyncMock()))
        game.private_recipients = {1: bad, 2: good}
        run(m.send_night_results(game))
        good.followup.send.assert_awaited_once()

    def test_role_guide_command_and_compact_character_cards(self):
        import main
        command = main.bot.tree.get_command("마피아게임")
        self.assertEqual([choice.name for choice in command.parameters[0].choices], ["모집", "직업설명"])
        interaction = S(response=S(send_message=AsyncMock()))
        run(command.callback(interaction, S(value="roles")))
        text = interaction.response.send_message.call_args.args[0]
        self.assertTrue(all(role in text for role in m.DESCRIPTIONS))
        self.assertLessEqual(len(text), 2000)
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.players[2].inbox = ["새로운 조사 결과"]
        details = m.role_details(game, game.players[2], results=False)
        self.assertNotIn(m.DESCRIPTIONS["경찰"], details)
        self.assertNotIn("새로운 조사 결과", details)
        self.assertIn("새로운 조사 결과", m.role_details(game, game.players[2]))

    def test_hacker_selecting_mafia_automatically_contacts_without_blocking(self):
        game = fixture(["마피아", "해커", "경찰", "의사", "군인", "탐정"])
        game.actions = {2: 1}
        game.attacks = {1: 3}
        game.resolve_night()
        self.assertIn(2, game.contact_attempts)
        self.assertEqual(game.players[2].connected_day, 2)
        self.assertFalse(game.players[3].alive)
        self.assertFalse(any("방해" in item for item in game.players[1].inbox))
        self.assertTrue(any("접선" in item for item in game.players[1].inbox))

    def test_correct_contact_never_rolls_and_only_unlocks_next_night(self):
        for role in ("스파이", "해커"):
            game = fixture(["마피아", role, "경찰", "의사", "군인", "탐정"])
            game.actions = {5: None, 6: None}
            with patch.object(m.random, "choice", return_value=1):
                game.assign_random_night_targets()
            with patch.object(m.random, "randint", side_effect=AssertionError("unexpected roll")):
                game.resolve_night()
            self.assertEqual(game.players[2].connected_day, 2)
            self.assertFalse(game.team_chat_available(game.players[1]))
            game.begin_next_night()
            self.assertTrue(game.team_chat_available(game.players[1]))
            self.assertEqual(game.success_rate(game.players[2], attack=True), 50)

    def test_random_contacts_exclude_previous_attempts_after_failure_and_dead_players(self):
        for role in ("스파이", "해커"):
            game = fixture(["마피아", role, "경찰", "의사", "영매", "군인", "기자"])
            game.players[5].alive = False
            game.players[6].used = True
            game.players[7].used = True
            game.night_selections = {}
            game.prepare_night()
            partner = game.players[2]
            for target, candidates in [(3, [1, 3, 4, 6, 7]), (4, [1, 4, 7]), (7, [1, 7]), (1, [1])]:
                game.choose_night_target(2, 1)
                self.assertNotIn(2, game.night_selections)
                for uid in (1, 3, 4):
                    game.choose_night_target(uid, None)
                self.assertTrue(game.all_choices_ready())
                with patch.object(m.random, "choice", return_value=target) as draw, patch.object(m.random, "randint", return_value=100):
                    run(m.finish_phase(game, expired=True))
                    draw.assert_called_once_with(candidates)
                self.assertEqual(game.actions[2], target)
                self.assertIn(target, partner.contact_targets)
                game.players[6].alive = False
                game.begin_next_night()
            self.assertTrue(game.team_access(partner))
            game.choose_night_target(2, 3)
            self.assertEqual((game.attacks if role == "스파이" else game.actions)[2], 3)

    def test_execution_promotes_partner_even_before_contact(self):
        for role in ("스파이", "해커"):
            for connected in (0, 1):
                game = fixture(["마피아", role, "경찰", "의사", "군인", "탐정"])
                partner = game.players[2]
                partner.connected_day = connected
                game.nominee = 1
                game.execution_votes = {3: True}
                game.resolve_execution()
                self.assertEqual(partner.role, "마피아")
                self.assertTrue(game.can_attack(partner))
                self.assertFalse(game.needs_night_action(partner))
                self.assertEqual(game.success_rate(partner, attack=True), 70)
                self.assertIn("이어받", m.role_details(game, partner, results=False))
                self.assertNotIn("이어받", game.render())
                game.choose_night_target(2, 3)
                with patch.object(m.random, "randint", return_value=71):
                    game.resolve_night()
                self.assertTrue(game.players[3].alive)
                self.assertEqual(sum("이어받" in line for line in partner.inbox), 1)

    def test_night_loss_promotes_only_surviving_partner(self):
        game = fixture(["마피아", "스파이", "경찰", "의사", "군인", "탐정"])
        game.players[2].connected_day = 1
        game.attacks = {2: 1}
        game.resolve_night()
        self.assertEqual(game.players[2].role, "마피아")
        self.assertIn("이어받", game.players[2].inbox[-1])
        game.begin_next_night()
        game.attacks = {2: 3}
        game.resolve_night()
        self.assertFalse(game.players[3].alive)

    def test_doctor_only_reports_actual_healing_once(self):
        for victim, roll, result in [(3, 1, "치료했어요."), (4, 1, "치료할 필요가 없었어요."),
                                     (3, 100, "치료할 필요가 없었어요.")]:
            game = fixture(["마피아", "의사", "경찰", "탐정", "스파이", "영매"])
            game.players[5].connected_day = 1
            game.actions = {2: 3}
            game.attacks = {1: victim, 5: victim}
            with patch.object(m.random, "randint", side_effect=[1, roll, roll]):
                game.resolve_night()
            self.assertEqual(game.players[2].inbox[1:], [f"1일 밤 · 치료 대상 P3 · {result}"])
            self.assertNotIn("치료 대상", str(game.news))
            self.assertTrue(game.players[3].alive)

    def test_doctor_heals_self_or_intercepting_soldier(self):
        for target in (2, 3):
            game = fixture(["마피아", "의사", "군인", "경찰"])
            game.actions = {2: target, 3: 4}
            game.attacks = {1: 2 if target == 2 else 4}
            with patch.object(m.random, "randint", side_effect=[1, 1]):
                game.resolve_night()
            self.assertIn(f"치료 대상 P{target} · 치료했어요.", game.players[2].inbox[-1])
            self.assertEqual(len(game.alive()), 4)

    def test_failed_doctor_does_not_learn_whether_target_was_attacked(self):
        game = fixture(["마피아", "의사", "경찰", "탐정"])
        game.actions = {2: 3}
        game.attacks = {1: 3}
        with patch.object(m.random, "randint", side_effect=[100, 1]):
            game.resolve_night()
        self.assertEqual(game.players[2].inbox[1:], [m.FAILURE_HINTS["의사"]])
        self.assertFalse(game.players[3].alive)

    def test_soldier_receives_private_result_when_target_is_not_attacked(self):
        game = fixture(["마피아", "군인", "경찰", "의사"])
        game.actions = {2: 3}
        game.attacks = {1: 4}
        game.resolve_night()
        self.assertEqual(game.players[2].inbox, ["1일 밤 · 보호 대상 P3 · 공격받지 않았어요."])
        self.assertFalse(game.players[2].used)
        self.assertNotIn("보호 대상", str(game.news))

    def test_soldier_reports_no_interception_for_missed_or_prevented_attack(self):
        for roll, actions in [(100, {2: 3}), (1, {2: 3, 4: 3})]:
            game = fixture(["마피아", "군인", "경찰", "의사"])
            game.actions = actions
            game.attacks = {1: 3}
            with patch.object(m.random, "randint", return_value=roll):
                game.resolve_night()
            self.assertEqual(game.players[2].inbox, ["1일 밤 · 보호 대상 P3 · 대신 맞을 공격이 없었어요."])
            self.assertFalse(game.players[2].used)

    def test_soldier_intercepts_once_and_failed_health_kills_soldier_not_target(self):
        game = fixture(["마피아", "군인", "경찰", "스파이", "의사", "탐정"])
        self.assertTrue(game.needs_night_action(game.players[2]))
        game.players[4].connected_day = 1
        game.actions = {2: 3}
        game.attacks = {1: 3, 4: 3}
        game.resolve_night()
        self.assertTrue(game.players[2].alive)
        self.assertTrue(game.players[2].used)
        self.assertFalse(game.players[3].alive)
        self.assertFalse(game.needs_night_action(game.players[2]))
        failed = fixture(["마피아", "군인", "경찰", "의사", "탐정", "기자"])
        failed.actions = {2: 3}
        failed.attacks = {1: 3}
        with patch.object(m.random, "randint", side_effect=[1, 100]):
            failed.resolve_night()
        self.assertFalse(failed.players[2].alive)
        self.assertTrue(failed.players[3].alive)
        self.assertIn("탈락", failed.players[2].inbox[-1])

    def test_shortening_discussion_requires_every_owner_and_veto_preserves_time(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase, game.deadline = "토론", 1000
        game.players[1].owner_id = game.players[2].owner_id = 99
        game.players[3].owner_id = game.players[4].owner_id = 100
        m.sessions[10] = game
        def interaction(owner):
            return S(user=S(id=owner), response=S(defer=AsyncMock(), send_message=AsyncMock()))
        with patch.object(m.time, "time", return_value=100), patch.object(m, "refresh", AsyncMock()):
            run(m.GameView(game).callback_for("토론 단축")(interaction(99)))
            self.assertEqual(game.phase, "토론")
            run(m.GameView(game).callback_for("반대")(interaction(100)))
            self.assertEqual(game.phase, "토론")
            self.assertEqual(game.deadline, 1000)
            run(m.GameView(game).callback_for("토론 단축")(interaction(99)))
            run(m.GameView(game).callback_for("찬성")(interaction(100)))
            self.assertEqual(game.phase, "투표")
        self.assertEqual(m.PHASE_SECONDS["토론"], 600)

    def test_role_card_shows_one_rate_and_never_lists_self_as_contact(self):
        game = fixture(["마피아", "스파이", "경찰", "의사"])
        mafia = game.players[1]
        mafia.skill_values = {"사격 | 권총": 25}
        alone = m.role_details(game, mafia)
        self.assertNotIn("마피아", alone)
        self.assertNotIn("성공률", alone)
        self.assertNotIn("접선한 동료", alone)
        game.players[2].connected_day = 1
        self.assertIn("접선한 동료 · P2", m.role_details(game, mafia))
        self.assertNotIn("접선한 동료 · P1", m.role_details(game, mafia))
        spy = game.players[2]
        spy.skill_values = {"은밀행동": 80, "사격 | 권총": 20}
        connected = m.role_details(game, spy)
        self.assertNotIn("스파이", connected)
        self.assertNotIn("성공률", connected)
        self.assertIn("접선한 동료 · P1", connected)
        spy.connected_day = 0
        self.assertNotIn("성공률", m.role_details(game, spy))
        self.assertNotIn("접선한 동료", m.role_details(game, spy))

    def test_team_chat_closes_when_only_one_connected_player_survives(self):
        game = fixture(["마피아", "스파이", "경찰", "의사"])
        m.sessions[10] = game
        self.assertFalse(game.team_chat_available(game.players[1]))
        game.players[2].connected_day = game.day + 1
        self.assertFalse(game.team_chat_available(game.players[1]))
        game.players[2].connected_day = game.day
        self.assertTrue(game.team_chat_available(game.players[1]))
        first, second = S(edit=AsyncMock()), S(edit=AsyncMock())
        game.team_windows = {1: (game.day, first), 2: (game.day, second)}
        game.players[2].alive = False
        self.assertFalse(m.chat_allowed(game, game.players[1].owner_id, 1, game.day))
        run(m.update_team_windows(game))
        self.assertFalse(game.team_windows)
        self.assertIsNone(first.edit.call_args.kwargs["view"])
        self.assertIsNone(second.edit.call_args.kwargs["view"])

    def test_medium_draws_from_living_and_dead_and_cannot_pick_manually(self):
        game = fixture([""] * 4)
        with patch.object(m.random, "sample", return_value=["영매"]), patch.object(m.random, "shuffle"):
            game.start()
        self.assertEqual([p.role for p in game.players.values()], ["마피아", "경찰", "의사", "영매"])
        medium = game.players[4]
        self.assertTrue(game.needs_night_action(medium))
        medium.skill_values = {"정신": 80}
        self.assertEqual(game.success_rate(medium), 90)
        game.players[2].alive = False
        self.assertIn(2, m.target_candidates(game, 4, "action"))
        self.assertNotIn(2, m.target_candidates(game, 3, "action"))
        self.assertNotIn(2, m.target_candidates(game, 1, "attack"))
        medium.owner_id = 99
        m.sessions[10] = game
        choice = m.TargetSelect(game, 4, "action")
        choice._values = ["2"]
        interaction = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()), edit_original_response=AsyncMock())
        with patch.object(m, "refresh", AsyncMock()):
            run(choice.callback(interaction))
        self.assertNotIn(4, game.actions)
        with patch.object(m.random, "choice", return_value=2) as draw:
            game.assign_random_night_targets()
            draw.assert_called_once_with([1, 2, 3])
        self.assertEqual(game.actions[4], 2)

    def test_medium_hears_only_written_will_or_empty_whisper(self):
        game = fixture(["마피아", "영매", "의사", "경찰", "군인", "기자"])
        game.players[6].alive = False
        game.players[6].last_words = "경찰의 말을 다시 생각해 봐."
        game.actions = {2: 6}
        game.resolve_night()
        result = game.players[2].inbox[-1]
        self.assertIn("P6", result)
        self.assertIn("경찰의 말을 다시 생각해 봐.", result)
        self.assertNotIn("P1", result)
        self.assertNotIn(6, game.night_history.get(2, set()))
        game.players[6].last_words = ""
        game.resolve_night()
        self.assertIn("희미한 숨소리", game.players[2].inbox[-1])

    def test_medium_tracks_failed_night_actions_but_not_votes_or_blocked_actions(self):
        game = fixture(["마피아", "영매", "경찰", "해커", "의사", "기자"])
        game.actions = {3: 6}
        game.attacks = {1: 6}
        with patch.object(m.random, "randint", return_value=100):
            game.resolve_night()
        self.assertEqual(game.night_history[3], {6})
        self.assertEqual(game.night_history[1], {6})
        game.votes = {1: 5}
        game.resolve_vote()
        self.assertNotIn(5, game.night_history[1])
        game.players[6].alive = False
        game.actions, game.attacks = {2: 3}, {}
        game.resolve_night()
        result = game.players[2].inbox[-1]
        self.assertIn("P3", result)
        self.assertIn("P6", result)
        self.assertNotIn("기자", result)
        blocked = fixture(["마피아", "영매", "경찰", "해커", "의사", "기자"])
        blocked.actions = {3: 6, 4: 3}
        blocked.resolve_night()
        self.assertNotIn(3, blocked.night_history)

    def test_last_words_prompt_is_private_and_reveals_no_killer(self):
        game = fixture(["마피아", "영매", "의사", "경찰", "군인", "기자"])
        game.players[6].owner_id = 99
        game.prepare_night()
        game.attacks = {1: 6}
        recipient = S(followup=S(send=AsyncMock()))
        game.private_recipients = {99: recipient}
        m.sessions[10] = game
        with patch.object(m, "refresh", AsyncMock()), patch.object(m.random, "choice", return_value=3):
            run(m.finish_phase(game))
        messages = recipient.followup.send.call_args_list
        self.assertEqual(len(messages), 2)
        self.assertTrue(all(call.kwargs["ephemeral"] for call in messages))
        self.assertFalse(any("P1" in call.args[0] for call in messages))
        prompt = messages[-1]
        self.assertIn("P6", prompt.args[0])
        self.assertIsInstance(prompt.kwargs["view"], m.LastWordsView)
        self.assertEqual(prompt.kwargs["view"].children[0].label, "유언 남기기")
        reader = S(user=S(id=99), response=S(defer=AsyncMock(), send_message=AsyncMock()), followup=S(send=AsyncMock()))
        run(m.GameView(game).callback_for("행동")(reader))
        self.assertIsInstance(reader.followup.send.call_args.kwargs["view"], m.LastWordsView)

    def test_last_words_modal_checks_owner_death_and_length(self):
        game = fixture(["마피아", "영매", "의사", "경찰"])
        game.players[3].owner_id = 99
        game.players[3].alive = False
        source = S(delete_original_response=AsyncMock())
        modal = m.LastWordsModal(game, 3, source)
        interaction = S(user=S(id=99), response=S(defer=AsyncMock()), edit_original_response=AsyncMock())
        modal.text._value = "한 명의 말만 믿지 마."
        run(modal.on_submit(interaction))
        self.assertEqual(game.players[3].last_words, "한 명의 말만 믿지 마.")
        source.delete_original_response.assert_awaited_once()
        self.assertFalse(m.last_words_allowed(game, 99, 3))
        reader = S(user=S(id=99), response=S(send_message=AsyncMock()))
        run(m.GameView(game).callback_for("행동")(reader))
        reader.response.send_message.assert_awaited_once()
        modal.text._value = "x" * 101
        run(modal.on_submit(interaction))
        self.assertNotEqual(game.players[3].last_words, "x" * 101)
        interaction.user.id = 100
        modal.text._value = "다른 사람의 글"
        run(modal.on_submit(interaction))
        self.assertEqual(game.players[3].last_words, "한 명의 말만 믿지 마.")
        interaction.user.id = 99
        game.players[3].alive = True
        run(modal.on_submit(interaction))
        self.assertEqual(game.players[3].last_words, "한 명의 말만 믿지 마.")

    def test_hidden_roles_use_the_same_options_and_short_failure_clues(self):
        game = fixture(["마피아", "경찰", "의사", "스파이", "기자", "군인", "영매"])
        game.players[6].alive = False
        panel = m.GameView(game)
        expected = None
        for player in game.alive():
            children = m.CharacterActionView(panel, player).children
            if game.random_night_action(player):
                self.assertFalse(children)
                expected_hint = "사용할 능력이 없어요" if player.role == "기자" else "무작위"
                self.assertIn(expected_hint, m.role_details(game, player, results=False))
                continue
            select = children[0]
            self.assertEqual(select.kind, "hidden")
            options = [(option.value, option.label) for option in select.options]
            if expected is None:
                expected = options
            self.assertEqual(options, expected)
            self.assertNotIn("6", [value for value, label in options])
            card = m.role_details(game, player, results=False)
            self.assertNotIn(player.role, card)
            self.assertNotIn("성공률", card)
        with patch.object(m.random, "randint", return_value=100):
            for player in game.alive():
                self.assertFalse(game.check(player))
                self.assertEqual(player.inbox[-1], m.FAILURE_HINTS[player.role])
                self.assertLessEqual(len(player.inbox[-1]), 25)
        self.assertEqual(m.FAILURE_HINTS["경찰"], m.FAILURE_HINTS["기자"])
        self.assertEqual(m.FAILURE_HINTS["탐정"], m.FAILURE_HINTS["기자"])
        self.assertEqual(m.FAILURE_HINTS["스파이"], m.FAILURE_HINTS["해커"])

    def test_hidden_choices_wait_only_for_manual_roles(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.night_selections = {}
        game.prepare_night()
        game.choose_night_target(1, 2)
        self.assertEqual(game.attacks, {1: 2})
        game.choose_night_target(2, 1)
        self.assertFalse(game.all_choices_ready())
        game.choose_night_target(3, 3)
        self.assertEqual(game.actions[3], 3)
        self.assertTrue(game.all_choices_ready())
        game.choose_night_target(4, 1)
        self.assertNotIn(4, game.actions)
        with patch.object(m.random, "choice", return_value=2) as draw:
            run(m.finish_phase(game))
            draw.assert_called_once_with([1, 2, 3])
        self.assertTrue(game.players[2].alive)
        self.assertTrue(game.players[4].used)
        game.votes = {p.player_id: None for p in game.alive()}
        game.resolve_vote()
        self.assertEqual(game.night_selections, {})

    def test_mixed_action_cards_omit_view_for_random_role_and_continue(self):
        game = fixture(["마피아", "탐정", "경찰", "의사"])
        m.sessions[10] = game
        for uid in (1, 2, 3):
            game.players[uid].owner_id = 99
        interaction = S(user=S(id=99), response=S(defer=AsyncMock()), followup=S(send=AsyncMock()))
        run(m.GameView(game).callback_for("행동")(interaction))
        first, random_card, last = interaction.followup.send.await_args_list
        self.assertTrue(all(c.kwargs["ephemeral"] for c in (first, random_card, last)))
        self.assertEqual(first.kwargs["view"].player_id, 1)
        self.assertNotIn("view", random_card.kwargs)
        self.assertIn("무작위", random_card.args[0])
        self.assertEqual(last.kwargs["view"].player_id, 3)

    def test_random_citizen_targets_are_private_once_per_night_and_vote_normally(self):
        for role in ("탐정", "기자", "군인", "영매"):
            game = fixture(["마피아", "경찰", "의사", role, "스파이"])
            game.day = 2
            game.players[5].alive = False
            game.players[4].owner_id = 99
            game.night_selections = {}
            game.prepare_night()
            m.sessions[10] = game
            interaction = S(user=S(id=99), response=S(defer=AsyncMock()), followup=S(send=AsyncMock()))
            run(m.GameView(game).callback_for("행동")(interaction))
            card = interaction.followup.send.await_args
            self.assertTrue(card.kwargs["ephemeral"])
            self.assertNotIn("view", card.kwargs)
            self.assertNotIn(role, card.args[0])
            with patch.object(m.random, "choice", return_value=2) as draw:
                game.assign_random_night_targets()
                game.assign_random_night_targets()
                draw.assert_called_once_with([1, 2, 3, 5] if role == "영매" else [1, 2, 3])
            game.choose_night_target(1, 4)
            game.choose_night_target(2, None)
            game.choose_night_target(3, None)
            run(m.finish_phase(game, expired=True))
            results = [call for call in interaction.followup.send.await_args_list if "행동 결과" in call.args[0]]
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].kwargs["ephemeral"])
            self.assertIn("무작위 대상 · P2", results[0].args[0])
            self.assertNotIn("무작위 대상", game.render())
            game.players[4].alive = True
            game.phase = "투표"
            self.assertEqual(m.CharacterActionView(m.GameView(game), game.players[4]).children[0].kind, "vote")

    def test_spent_one_time_roles_do_not_draw_again(self):
        game = fixture(["마피아", "경찰", "의사", "기자", "군인"])
        game.players[4].used = game.players[5].used = True
        game.night_selections = {}
        game.prepare_night()
        with patch.object(m.random, "choice") as draw:
            game.assign_random_night_targets()
            draw.assert_not_called()
        for uid in (1, 2, 3):
            game.choose_night_target(uid, None)
        self.assertTrue(game.all_choices_ready())

    def test_hidden_invalid_target_preserves_secret_and_timeout_choices_are_valid(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.night_selections = {}
        game.prepare_night()
        game.choose_night_target(1, 1)
        self.assertIn(1, game.invalid_selections)
        self.assertIsNone(game.attacks[1])
        with patch.object(m.random, "choice", side_effect=lambda values: values[0]):
            game.fill_missing_night_choices()
        self.assertTrue(game.all_choices_ready())
        game.resolve_night()
        self.assertIn("공격이 빗나갔어요.", game.players[1].inbox)
        for player in game.players.values():
            self.assertTrue(player.alive)

    def test_game_start_activates_hidden_choices_and_roles_reveal_only_at_ending(self):
        game = fixture([""] * 4)
        with patch.object(m.random, "sample", return_value=["영매"]), patch.object(m.random, "shuffle"):
            game.start()
        self.assertEqual(game.night_selections, {})
        self.assertFalse(game.all_choices_ready())
        self.assertNotIn("경찰", game.render())
        self.assertNotIn("영매", game.render())
        game.phase = "종료"
        self.assertIn("마피아", game.render())
        self.assertIn("영매", game.render())

    def test_team_chat_repost_sends_new_private_window_before_deleting_old(self):
        game = fixture(["마피아", "스파이", "경찰", "의사"])
        m.sessions[10] = game
        game.players[1].owner_id = 99
        game.players[2].owner_id = 100
        game.players[2].connected_day = 1
        order = []
        first_old = S(edit=AsyncMock(), delete=AsyncMock(side_effect=lambda: order.append("delete")))
        second_old = S(edit=AsyncMock(), delete=AsyncMock())
        first_new, second_new = S(edit=AsyncMock(), delete=AsyncMock()), S(edit=AsyncMock(), delete=AsyncMock())
        def send_first(*args, **kwargs):
            order.append("send")
            return first_new
        first = S(followup=S(send=AsyncMock(side_effect=send_first)))
        second = S(followup=S(send=AsyncMock(return_value=second_new)))
        game.private_recipients = {99: first, 100: second}
        game.team_windows = {1: (1, first_old), 2: (1, second_old)}
        run(m.update_team_windows(game, repost=True))
        self.assertEqual(order, ["send", "delete"])
        self.assertIs(game.team_windows[1][1], first_new)
        self.assertIs(game.team_windows[2][1], second_new)
        self.assertTrue(first.followup.send.call_args.kwargs["ephemeral"])
        self.assertTrue(first.followup.send.call_args.kwargs["wait"])
        game.private_recipients[99] = S(followup=S(send=AsyncMock(side_effect=OSError)))
        run(m.update_team_windows(game, repost=True))
        self.assertIs(game.team_windows[1][1], first_new)
        first_new.edit.assert_awaited_once()

    def test_defense_verdict_tie_abstention_and_same_day(self):
        for ballots in ({1: True, 3: False}, {}):
            game = fixture(["마피아", "경찰", "의사", "군인"])
            game.phase = "투표"
            game.votes = {1: 2, 2: 2, 3: 2, 4: None}
            game.resolve_vote()
            self.assertEqual((game.phase, game.day, game.nominee), ("최후변론", 1, 2))
            self.assertTrue(game.players[2].alive)
            self.assertIn("P2", game.render())
            self.assertFalse(game.all_choices_ready())
            game.phase = "처형 투표"
            game.execution_votes = ballots
            game.resolve_execution()
            self.assertTrue(game.players[2].alive)
            self.assertEqual((game.phase, game.day, game.nominee), ("밤", 2, None))

    def test_execution_controls_reject_nominee_and_accept_owned_characters(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase, game.nominee = "처형 투표", 2
        for p in game.players.values():
            p.owner_id = 42
        m.sessions[10] = game
        interaction = S(user=S(id=42), response=S(send_message=AsyncMock(), defer=AsyncMock()),
                        followup=S(send=AsyncMock()))
        panel = m.GameView(game)
        self.assertIn("처형 투표", [b.label for b in panel.children])
        run(panel.callback_for("처형 찬성", 2)(interaction))
        self.assertEqual(game.execution_votes, {})
        with patch.object(m, "refresh", AsyncMock()):
            for pid in (1, 3):
                run(panel.callback_for("처형 찬성", pid)(interaction))
            self.assertFalse(game.all_choices_ready())
            run(panel.callback_for("처형 반대", 4)(interaction))
        self.assertFalse(game.players[2].alive)
        self.assertEqual(game.phase, "밤")

    def test_hacker_forges_investigations_even_when_investigator_would_fail(self):
        for role in ("경찰", "탐정", "기자", "영매"):
            game = fixture(["해커", role, "의사", "마피아", "군인", "기자"])
            game.day = 2
            game.actions = {1: 2, 2: 3}
            game.night_history[3] = {6}
            game.players[6].alive = False
            checks = []
            def check(player, **kwargs):
                checks.append(player.player_id)
                return player.player_id == 1
            with patch.object(game, "check", side_effect=check):
                game.resolve_night()
            self.assertNotIn(2, checks)
            result = game.players[2].inbox[-1]
            self.assertFalse(any("방해" in line or "실패" in line for line in game.players[2].inbox))
            if role == "경찰":
                self.assertIn("마피아팀", result)
            elif role == "탐정":
                self.assertNotIn("아무도 없음", result)
            elif role == "기자":
                self.assertTrue(game.players[2].used)
                self.assertNotIn("역할은 의사", result)
                self.assertTrue(any("【기사】" in line for line in game.news))
            else:
                self.assertIn("흔적이 없어요", result)

    def test_hacked_medium_receives_fabricated_last_words(self):
        game = fixture(["해커", "영매", "의사", "마피아"])
        game.players[3].alive = False
        game.players[3].last_words = "진짜 유언"
        game.actions = {1: 2, 2: 3}
        game.resolve_night()
        self.assertIn("P3의 목소리", game.players[2].inbox[-1])
        self.assertNotIn("진짜 유언", game.players[2].inbox[-1])


    def test_vote_tally_is_anonymous_and_survives_defense_and_execution(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase = "투표"
        game.votes = {1: 2, 2: 3, 3: 2}
        game.resolve_vote()
        self.assertEqual(game.vote_summary, ["P2 · 2표", "P3 · 1표", "기권 · 1표"])
        self.assertIn("득표 결과", game.render())
        with patch.object(m, "refresh", AsyncMock()):
            run(m.finish_phase(game, expired=True))
        self.assertIn("P2 · 2표", game.render())
        game.execution_votes = {1: False, 3: False, 4: False}
        game.resolve_execution()
        self.assertIn("P2 · 2표", game.render())
        game.resolve_night()
        self.assertEqual(game.vote_summary, [])

    def test_tied_and_abstained_votes_also_show_tallies(self):
        for votes in ({1: 2, 2: 1}, {1: None, 2: None}):
            game = fixture(["마피아", "경찰", "의사", "군인"])
            game.votes = votes
            game.resolve_vote()
            self.assertEqual(game.phase, "밤")
            self.assertIn("득표 결과", game.render())
            self.assertFalse(any(" · 0표" in line for line in game.vote_summary))
            self.assertEqual(len(game.vote_summary), 3 if any(" · 1표" in line for line in game.vote_summary) else 1)


    def test_execution_vote_opens_all_owned_choices_privately(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase, game.nominee = "처형 투표", 2
        for p in game.players.values():
            p.owner_id = 99
        game.players[4].alive = False
        m.sessions[10] = game
        interaction = S(user=S(id=99), response=S(defer=AsyncMock()),
                        followup=S(send=AsyncMock()))
        run(m.GameView(game).callback_for("처형 투표")(interaction))
        calls = interaction.followup.send.call_args_list
        self.assertEqual(len(calls), 2)
        for call, name in zip(calls, ("P1", "P3")):
            self.assertIn(name, call.args[0])
            self.assertTrue(call.kwargs["ephemeral"])
            self.assertEqual([b.label for b in call.kwargs["view"].children], ["처형 찬성", "처형 반대"])


    def test_each_failed_role_check_adds_only_one_failure_hint(self):
        for role in m.ROLE_SKILLS:
            game = fixture([role])
            with patch.object(m.random, "randint", return_value=100):
                self.assertFalse(game.check(game.players[1]))
            self.assertEqual(game.players[1].inbox.count(m.FAILURE_HINTS[role]), 1)
            self.assertEqual(len(game.players[1].inbox), 2)


    def test_success_rate_sums_all_matching_skills_before_bonus(self):
        game = fixture(["마피아", "경찰", "의사", "영매"])
        cases = [
            (1, {"사격 | 권총": 10, "사격(라/산)": 20, "관찰력": 80}, 88),
            (2, {"추적": 10, "과학 | 수사과학": 15, "관찰력": 20, "건강": 90}, 77),
            (3, {"응급처치": 10, "의료": 20, "의학": 10}, 74),
            (4, {"정신": 10, "오컬트": 20}, 68),
            (2, {"추적": 100, "관찰력": 100}, 90),
            (2, {"추적": -20, "관찰력": 10}, 56),
        ]
        for pid, skills, expected in cases:
            game.players[pid].skill_values = skills
            self.assertEqual(game.success_rate(game.players[pid]), expected)
        self.assertEqual(game.success_rate(game.players[1], attack=True), 88)


    def test_nonmedium_cannot_submit_dead_target_from_hidden_picker(self):
        game = fixture(["마피아", "경찰", "의사", "영매"])
        game.players[3].alive = False
        game.players[2].owner_id = 99
        m.sessions[10] = game
        select = m.TargetSelect(game, 2, "hidden")
        select._values = ["3"]
        interaction = S(user=S(id=99), response=S(send_message=AsyncMock(), defer=AsyncMock()))
        run(select.callback(interaction))
        self.assertIn("탈落".replace("落", "락"), interaction.response.send_message.call_args.args[0])
        interaction.response.defer.assert_not_awaited()
        self.assertNotIn(2, game.actions)


    def test_police_results_name_teams_not_roles(self):
        for role, team in (("마피아", "마피아팀"), ("스파이", "시민팀"), ("해커", "마피아팀"), ("의사", "시민팀")):
            game = fixture(["경찰", role, "의사", "군인"])
            game.actions = {1: 2}
            game.resolve_night()
            self.assertIn(f"조사 결과는 {team}예요.", game.players[1].inbox[-1])



class DiscussionAnnouncementTests(unittest.TestCase):
    def test_new_public_notice_has_only_current_poll_buttons(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        game.phase = "토론"
        game.discussion_round = 2
        game.discussion_votes = {1: True}
        interaction = S(channel=S(send=AsyncMock()), followup=S(send=AsyncMock()))
        run(m.announce_discussion(interaction, game, "토론 연장 신청"))
        options = interaction.channel.send.call_args.kwargs
        self.assertFalse(options.get("ephemeral", False))
        interaction.followup.send.assert_not_awaited()
        self.assertEqual([b.label for b in options["view"].children], ["찬성", "반대"])
        self.assertEqual(options["view"].discussion_round, 2)
        game.discussion_votes = None
        run(m.announce_discussion(interaction, game, "반대로 유지"))
        self.assertNotIn("view", interaction.channel.send.call_args.kwargs)


class TimerSchedulingTests(unittest.TestCase):
    def test_new_phase_replaces_timer_and_end_cancels_it(self):
        game = fixture(["마피아", "경찰", "의사", "군인"])
        previous = S(cancel=unittest.mock.Mock())
        next_task = S(cancel=unittest.mock.Mock())
        game.phase_task = previous
        def create_task(coroutine):
            coroutine.close()
            return next_task
        with patch.object(m.asyncio, "current_task", return_value=None), patch.object(m.asyncio, "create_task", side_effect=create_task) as schedule, patch.object(m.time, "time", return_value=100):
            m.set_phase_timer(game)
            previous.cancel.assert_called_once()
            self.assertEqual(game.deadline, 220)
            self.assertIs(game.phase_task, next_task)
            game.phase = "종료"
            m.set_phase_timer(game)
            next_task.cancel.assert_called_once()
            self.assertIsNone(game.phase_task)
            self.assertEqual(game.deadline, 0)
            schedule.assert_called_once()


if __name__ == "__main__":
    unittest.main()
