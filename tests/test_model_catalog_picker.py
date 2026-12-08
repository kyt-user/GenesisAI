"""模型选择使用目录资料，并保留用户选定的 API 模型标识。"""

from io import StringIO

import pytest
from rich.console import Console

from genesisai.app import onboarding, select
from genesisai.model.providers import catalog
from genesisai.model.settings import ProviderSettings, load_settings, save_settings, settings_path


@pytest.fixture
def model_options(monkeypatch):
    options = (
        catalog.ModelOption('vision-api-a', 'Vision Model'),
        catalog.ModelOption('vision-api-b', 'Vision Model'),
        catalog.ModelOption('text-api', 'Text Model'),
    )
    monkeypatch.setattr(catalog, 'get_model_options', lambda *args: options)
    monkeypatch.setattr(catalog, 'image_support_label', lambda *args: '图片能力未确认')
    monkeypatch.setattr(catalog, 'model_selection_issue', lambda *args: None)
    return options


def terminal():
    output = StringIO()
    return Console(file=output, width=120, force_terminal=False), output


def settings(**changes):
    values = dict(provider='deepseek', model='vision-api-a', api_key='fixture',
                  base_url='https://api.deepseek.com')
    values.update(changes)
    return ProviderSettings(**values)


def test_dynamic_model_list_uses_real_endpoint_and_selects_current_model(
    tmp_path, monkeypatch, model_options,
):
    console, _ = terminal()
    requests = []

    def options(provider, endpoint):
        requests.append((provider.id, endpoint))
        return model_options

    monkeypatch.setattr(catalog, 'get_model_options', options)

    def choose(console, title, rows, *, index, searchable, footer):
        assert searchable
        assert rows[index][0] == 'Text Model'
        assert '输入名称搜索' in footer
        return index

    monkeypatch.setattr(select, 'select', choose)
    initial = settings(model='text-api', base_url='https://configured.example/v1', context={'history_tokens': 6000})
    updated = onboarding.select_model_only(console, initial, directory=tmp_path)
    assert updated == initial
    assert requests == [('deepseek', initial.base_url)]


def test_current_custom_id_remains_selectable_when_catalog_does_not_list_it(
    tmp_path, monkeypatch, model_options,
):
    console, _ = terminal()

    def choose(console, title, rows, **kwargs):
        assert rows[kwargs['index']][0] == 'private-deployment'
        assert '当前模型' in rows[kwargs['index']][1]
        return kwargs['index']

    monkeypatch.setattr(select, 'select', choose)
    updated = onboarding.select_model_only(console, settings(model='private-deployment'), directory=tmp_path)
    assert updated.model == 'private-deployment'
    assert load_settings(tmp_path).model == 'private-deployment'


@pytest.mark.parametrize('typed', ['vision-api-a', 'private-api'])
def test_custom_id_is_preserved_without_rewriting_or_capability_questions(
    tmp_path, monkeypatch, model_options, typed,
):
    console, output = terminal()
    monkeypatch.setattr(select, 'select', lambda console, title, rows, **kwargs: len(rows) - 1)
    monkeypatch.setattr(select, 'prompt_text', lambda *args, **kwargs: typed)
    updated = onboarding.select_model_only(console, settings(), directory=tmp_path)
    assert updated.model == typed
    assert ('目录暂未识别' in output.getvalue()) == (typed == 'private-api')


def test_display_name_matches_require_choice_between_real_ids(tmp_path, monkeypatch, model_options):
    console, _ = terminal()
    menus = []

    def choose(console, title, rows, **kwargs):
        menus.append(rows)
        return len(rows) - 1 if len(menus) == 1 else 1

    monkeypatch.setattr(select, 'select', choose)
    monkeypatch.setattr(select, 'prompt_text', lambda *args, **kwargs: '  VISION   model ')
    updated = onboarding.select_model_only(console, settings(), directory=tmp_path)
    assert updated.model == 'vision-api-b'
    assert len(menus) == 2
    assert [row[1].split(' · ')[0] for row in menus[1]] == ['vision-api-a', 'vision-api-b']


def test_canceling_matched_name_does_not_write_configuration(tmp_path, monkeypatch, model_options):
    console, _ = terminal()
    picks = iter([len(model_options), None])
    monkeypatch.setattr(select, 'select', lambda *args, **kwargs: next(picks))
    monkeypatch.setattr(select, 'prompt_text', lambda *args, **kwargs: 'Vision Model')
    assert onboarding.select_model_only(console, settings(), directory=tmp_path) is None
    assert not settings_path(tmp_path).exists()


def test_custom_id_can_match_after_catalog_refresh(tmp_path, monkeypatch, model_options):
    console, output = terminal()
    refreshed = []
    new_model = catalog.ModelOption('just-released', 'New Vision')
    monkeypatch.setattr(catalog, 'get_model_options', lambda *args: model_options + tuple(refreshed))

    def support(provider, model, endpoint):
        if model == new_model.id:
            refreshed.append(new_model)
        return '支持图片'

    monkeypatch.setattr(catalog, 'image_support_label', support)
    monkeypatch.setattr(select, 'select', lambda console, title, rows, **kwargs: len(rows) - 1)
    monkeypatch.setattr(select, 'prompt_text', lambda *args, **kwargs: new_model.id)
    updated = onboarding.select_model_only(console, settings(), directory=tmp_path)
    assert updated.model == new_model.id
    assert '目录暂未识别' not in output.getvalue()


def test_searchable_menu_keeps_nonzero_initial_selection(monkeypatch):
    console, _ = terminal()
    monkeypatch.setattr(select, '_read_key', lambda: 'enter')
    rows = [('First', 'a'), ('Saved model', 'b'), ('Third', 'c')]
    assert select._searchable_select(console, 'Models', rows, 1, '') == 1


@pytest.mark.parametrize('custom_input', [False, True], ids=['saved-model', 'custom-id'])
def test_specialized_model_rejection_preserves_configuration(
    tmp_path, monkeypatch, model_options, custom_input,
):
    console, output = terminal()
    initial = settings(model='vision-api-a' if custom_input else 'speech-only',
                       base_url='https://configured.example/v1')
    save_settings(initial, tmp_path)
    previous = settings_path(tmp_path).read_bytes()
    checks = []

    def issue(provider, model, endpoint):
        checks.append((provider.id, model, endpoint))
        return '该模型不支持文字输入，无法用于 Genesis 对话任务' if model == 'speech-only' else None

    monkeypatch.setattr(catalog, 'model_selection_issue', issue)
    monkeypatch.setattr(select, 'select', lambda console, title, rows, **kwargs:
                        len(rows) - 1 if custom_input else kwargs['index'])
    monkeypatch.setattr(select, 'prompt_text', lambda *args, **kwargs: 'speech-only')

    assert onboarding.select_model_only(console, initial, directory=tmp_path) is None
    assert '不支持文字输入' in output.getvalue()
    assert '目录暂未识别' not in output.getvalue()
    assert checks == [('deepseek', 'speech-only', initial.base_url)]
    assert settings_path(tmp_path).read_bytes() == previous
