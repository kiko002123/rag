import unittest
from app.access import signup_mode
from app.workspace import observations
from src.kb.parsing.redaction import BusinessRedaction

class B16Tests(unittest.TestCase):
    def test_business(self):
        mask=BusinessRedaction(None)
        self.assertFalse(mask.mask("项目名称：模拟平台，表名：example_data")[1])
        self.assertTrue(mask.mask("密码：example-only")[1])
        self.assertTrue(mask.mask("sk-"+"x"*20)[1])

    def test_signup(self):
        self.assertEqual(signup_mode({}),"open")
        self.assertEqual(signup_mode({"registration":False}),"closed")
        self.assertEqual(signup_mode({"approval":True}),"review")
        self.assertEqual(signup_mode({"invite_only":True}),"invite")

    def test_observations(self):
        result=observations("查询现场采集标志是否正常。\n删除数据库记录。\n密码：example-only")
        self.assertEqual(len(result),1)
        self.assertIn("采集标志",result[0])
