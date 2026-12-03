"""Anonymous publication only projects selected immutable research PR observations."""
from urllib.error import HTTPError
from urllib.request import urlopen
import json
import unittest

from tests import test_research_pr


class PublicResearchPR(unittest.TestCase):
    setUp = test_research_pr.ResearchPR.setUp
    grant = test_research_pr.ResearchPR.grant
    call = test_research_pr.ResearchPR.call
    claim = test_research_pr.ResearchPR.claim
    sync = test_research_pr.ResearchPR.sync
    submit = test_research_pr.ResearchPR.submit

    def test_anonymous_selection_separate_from_scientific_acceptance(self):
        data = "site,count\nDelta,3\n"
        head = self.remote.push(data)
        self.sync()
        contribution = self.submit(data)
        claim = contribution["claim"]
        url = self.url + "/v1/topics/lab/results/" + claim

        def view():
            with urlopen(url, timeout=3) as response:
                return json.load(response)["result"]

        config = {"previous":None,"visibility":"public","demo":True,"name":"公开科研资料（模拟）",
                  "summary":"一次观察","goal":"单样本","scope":"选定记录","roadmap":["核对"],
                  "maintainers":["模拟管理者"],"participation":{"version":"1","steps":["读合同"]},"files":{}}

        def publish(records, visibility="public"):
            draft = dict(config, records=records,visibility=visibility)
            config["previous"] = self.call("admin","topic-configure",**draft)["configuration"]

        base = [self.revision, claim]
        binding = contribution["github_submission"]
        publish(base)
        self.assertEqual(view()["pr_observations"], [])
        self.assertNotIn(head, json.dumps(view()))
        publish([*base, binding])
        entry, = view()["pr_observations"]
        self.assertEqual(set(entry), {"kind","id","pr","head","base","observed_at","scope"})
        self.assertEqual((entry["kind"],entry["head"],entry["id"]),("github_submission",head,binding))
        merge = self.remote.merge()
        self.sync()
        self.assertNotIn(merge,json.dumps(view()))
        receipts = self.call("admin","topic-candidates",kind="github_merge_receipt")["items"]
        receipt = receipts[0]["id"]
        publish([*base, receipt])
        result = view()
        entry, = result["pr_observations"]
        self.assertEqual(set(entry), {"kind","id","pr","head","base","merge_sha","comparison","observed_at","scope"})
        self.assertEqual((entry["merge_sha"],entry["head"],entry["comparison"]), (merge,head,"materials_matched"))
        self.assertEqual(entry["scope"],"submitted_files_and_merge_parents")
        self.assertGreater(entry["observed_at"],0)
        self.assertEqual((result["adoption"],result["machine"],result["reviews"]), ("not_published",[],[]))
        self.assertNotIn(binding,json.dumps(result))
        self.assertNotIn("member/fork",json.dumps(result))
        for records, visibility in (([self.revision, receipt],"public"), ([*base,receipt],"private")):
            publish(records,visibility)
            with self.assertRaises(HTTPError) as error:
                view()
            self.assertEqual(error.exception.code,404)
