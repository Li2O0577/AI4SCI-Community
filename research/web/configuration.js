"use strict";
async function configurationDesk() {
  const generation = view;
  const panel = byId("content");
  const labels = {questions:I18n.msg("研究问题", "Research questions"), templates:I18n.msg("任务模板", "Task templates"), tasks:I18n.msg("任务合同", "Task contracts"), nodes:I18n.msg("路线节点", "Research map nodes"),
                  profile:I18n.msg("专题说明与参与指南", "Topic description and participation guide"), admission:I18n.msg("成员准入规则", "Admission policy"), quotas:I18n.msg("配置额度", "Configured quotas")};
  try {
    const inventory = await api("config-inventory");
    if (view !== generation) return;
    const selectors = [];
    panel.append(node("h2", I18n.msg("导出配置", "Export configuration")), node("p", I18n.msg("选择允许迁移的配置，并审阅其中的自定义文字。", "Select configuration to transfer and review its custom text.")));
    for (const [key, values] of Object.entries(inventory.selection)) {
      const box = node("fieldset");
      box.append(node("legend", labels[key]));
      const list = Array.isArray(values);
      for (const value of list ? values : values ? [true] : []) {
        const label = node("label"), input = node("input");
        input.type = "checkbox";
        I18n.append(label,input,list ? value : labels[key]);
        box.append(label);
        selectors.push({key, value, input, list});
      }
      panel.append(box);
    }
    const exportResult = node("div");
    panel.append(button(I18n.msg("检查所选配置", "Check selected configuration"), async () => {
      exportResult.replaceChildren();
      try {
        const selection = {};
        for (const item of selectors.filter(entry => entry.input.checked)) {
          if (item.list) (selection[item.key] ||= []).push(item.value);
          else selection[item.key] = true;
        }
        const {package: data} = await api("config-export", {selection});
        if (view !== generation) return;
        exportResult.append(details(I18n.msg("查看导出内容", "View export contents"), data),
          button(I18n.msg("下载配置包", "Download configuration package"), () => download(session.project + "-configuration.json", data)));
      } catch (err) { if (view === generation) status(err.uiMessage || err.message, true); }
    }), exportResult);
    panel.append(node("h2", I18n.msg("导入专题配置", "Import topic configuration")), node("p", I18n.msg("选择配置文件，在当前项目预览引用、冲突与缺少的服务。公开内容须再次授权。", "Choose a configuration file to preview references, conflicts and missing services in this project. Public content will need fresh approval.")));
    const sourceLabel = node("label", I18n.msg("配置包", "Configuration package")), source = node("input");
    source.type = "file"; source.accept = ".json,application/json"; sourceLabel.append(source);
    const slotsArea = node("div"), result = node("div");
    let data = null, slots = [], reviewed = null, edit = 0;
    const reset = () => { ++edit; reviewed = null; result.replaceChildren(); };
    source.onchange = async () => {
      reset(); slotsArea.replaceChildren(); data = null; slots = [];
      const file = source.files[0];
      if (!file) return;
      try {
        if (file.size > 2 * 1024 * 1024) throw I18n.error(I18n.msg("请选择小于 2 MiB 的 JSON 文件", "Select a JSON file no larger than 2 MiB."));
        const parsed = JSON.parse(await file.text());
        if (view !== generation || source.files[0] !== file) return;
        const names = new Set();
        for (const section of [parsed.tasks, parsed.templates])
          for (const item of Object.values(section || {}))
            if (item?.contract?.github?.repository_slot) names.add(item.contract.github.repository_slot);
        for (const name of names) {
          const box = node("fieldset"); box.append(node("legend", name));
          const repo = node("select");
          const prompt = node("option", I18n.msg("请选择目标项目已授权的仓库", "Select a repository authorized for the target project")); prompt.value = ""; repo.append(prompt);
          for (const [index, binding] of inventory.repositories.entries()) {
            const item = node("option", binding.repository); item.value = String(index); repo.append(item);
          }
          repo.id = "config-target-repository-" + slots.length;
          const label = node("label", I18n.msg("目标仓库", "Target repository")); label.htmlFor = repo.id;
          repo.onchange = reset; box.append(label, repo);
          if (!inventory.repositories.length) box.append(node("p", I18n.msg("请先为本项目授权 GitHub 仓库，然后重新打开配置迁移。", "Authorize a GitHub repository for this project, then reopen Configuration transfer.")));
          slots.push({name, repo}); slotsArea.append(box);
        }
        data = parsed;
      } catch (err) { if (view === generation) status(err.uiMessage || err.message, true); }
    };
    const preview = button(I18n.msg("预览目标项目", "Preview target project"), async () => {
      reset();
      try {
        if (!data) throw I18n.error(I18n.msg("请选择配置包", "Select a configuration package."));
        const currentEdit = edit;
        const body = {package: data, bindings: {}};
        for (const slot of slots) if (slot.repo.value !== "")
          body.bindings[slot.name] = inventory.repositories[Number(slot.repo.value)];
        const checked = await api("config-preview", body);
        if (view !== generation || currentEdit !== edit) return;
        result.replaceChildren(node("p", checked.already_imported ? I18n.msg("已导入相同配置", "This configuration has already been imported.") : checked.ready ? I18n.msg("可以导入", "Ready to import") : I18n.msg("需先处理以下问题", "Resolve these issues before importing.")));
        result.append(details(I18n.msg("预览详情", "Preview details"), checked));
        if (checked.ready && !checked.already_imported) {
          reviewed = {...body, digest: checked.digest};
          result.append(button(I18n.msg("确认在本项目导入", "Confirm import into this project"), async () => {
            if (!reviewed) return;
            try {
              const receipt = await api("config-import", reviewed);
              if (generation === view) result.replaceChildren(node("p", I18n.msg("导入完成，回执 {0}", "Import complete. Receipt: {0}",receipt.receipt)));
            } catch (err) { if (view === generation) status(err.uiMessage || err.message, true); }
          }));
        }
      } catch (err) { if (view === generation) status(err.uiMessage || err.message, true); }
    });
    panel.append(sourceLabel, slotsArea, preview, result);
  } catch (err) { if (view === generation) status(err.uiMessage || err.message, true); }
}
