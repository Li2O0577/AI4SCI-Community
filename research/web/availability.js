"use strict";

// The server owns the decision. These labels explain its published reason codes.
function availabilityReasons(availability) {
  const t = I18n.msg;
  const reasons = {
    superseded_revision: t("已有更新的任务版本，请查看当前版本", "A newer task version is available. Open the current version."),
    task_unavailable: t("维护者已关闭、阻塞或停用此任务", "A maintainer has closed, blocked or retired this task."),
    execution_dependency: t("前置任务尚未提交成果", "A prerequisite task has no submitted result."),
    invitation_required: t("仅持有本任务版本有效邀请的成员可领取", "A valid invitation to this task version is required."),
    resource_mismatch: t("登记的能力或尚未预留的资源未达到合同要求", "Registered capabilities or available resources do not meet the contract."),
    slot_busy: t("执行槽已被占用", "All execution slots are in use."),
    budget_exhausted: t("平台证据额度不足", "Insufficient evidence storage quota."),
    input_unavailable: t("固定输入材料不可用", "A pinned input file is unavailable."),
    dependency_needs_review: t("上游必要主张待复核", "An upstream prerequisite claim needs reassessment."),
  };
  const causes = {
    objection: t("存在尚待处置的审阅异议", "A review objection is pending."),
    withdrawal: t("原采纳已撤回", "The original adoption was withdrawn."),
    awaiting_adoption: t("尚未获得采纳", "Adoption is pending."),
    changed_dependency: t("原依赖的采纳版本已变化", "The adopted version of the dependency changed."),
    impact: t("依赖发生变化，已有待复核影响", "A changed dependency has triggered reassessment."),
    conflicting_reports: t("同一证书存在相互冲突的检查报告", "Check reports conflict for the same certificate."),
    unavailable_evidence: t("证据已不可用或原主张已被替代", "Evidence is unavailable or the original claim was superseded."),
  };
  return (availability?.reasons || []).map(reason => {
    const label = reasons[reason.code] || reason.message || reason.code;
    return causes[reason.cause] ? t("{0}：{1}", "{0} {1}", label, causes[reason.cause]) : label;
  });
}
