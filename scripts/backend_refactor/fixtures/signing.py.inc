
# 只有 API 进程读取签章服务的配置。初始化和迁移共用镜像，无须客户证书。
app.state.sign_api_url = os.environ["SIGN_API_URL"]
app.state.sign_token = os.environ["API_TOKEN"]
app.state.sign_certificate = Path(os.environ["SIGN_CERT_FILE"]).read_bytes()
if not app.state.sign_certificate:
    raise RuntimeError("客户证书为空")
