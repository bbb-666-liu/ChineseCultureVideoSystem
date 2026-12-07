"""
================================================================================
  utils/sms_sender.py — 短信验证码发送模块 (国阳云)
================================================================================

  通过国阳云短信服务（阿里云 API 网关）发送短信验证码。
  接口文档: http://help.guoyangyun.com/Problem/Qm.html
"""

import logging
import requests
import config

logger = logging.getLogger(__name__)


def send_sms(phone: str, code: str) -> tuple:
    """向指定手机号发送短信验证码。

    Args:
        phone: 11 位手机号
        code: 4 位数字验证码

    Returns:
        (success: bool, message: str)
        - 成功: (True, "")
        - 失败: (False, "错误描述")
    """
    # 模板变量：**code** 为验证码，**minute** 为有效期分钟数
    param = f"**code**:{code},**minute**:{config.SMS_CODE_EXPIRE_MINUTES}"

    query_params = {
        "mobile": phone,
        "param": param,
        "smsSignId": config.SMS_SIGN_ID,
        "templateId": config.SMS_TEMPLATE_ID,
    }

    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": "APPCODE " + config.SMS_APPCODE,
    }

    try:
        resp = requests.post(
            config.SMS_API_URL,
            headers=headers,
            params=query_params,
            timeout=10,
        )
        resp.encoding = "utf-8"

        data = resp.json()
        logger.info(f"[SMS] phone={phone[:3]}****{phone[-4:]}  "
                     f"http={resp.status_code}  body={resp.text.strip()}")

        # 国阳云返回格式: {"code": "0", "msg": "成功"} 或 {"code": "1404", "msg": "黑名单"}
        api_code = str(data.get("code", ""))
        api_msg = str(data.get("msg", "")) if data.get("msg") else ""

        if resp.status_code == 200 and api_code == "0":
            return True, ""
        elif api_msg:
            return False, api_msg
        else:
            return False, f"未知错误 (code={api_code})"

    except requests.exceptions.Timeout:
        return False, "短信服务请求超时，请稍后重试"
    except requests.exceptions.ConnectionError:
        return False, "无法连接短信服务，请检查网络"
    except requests.exceptions.RequestException as e:
        return False, f"短信服务异常: {e}"
    except (ValueError, KeyError):
        return False, "短信服务返回异常，请稍后重试"
