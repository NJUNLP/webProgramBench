from pathlib import Path
import json
from test_catalog import exercise

SCENE = Path(__file__).resolve().parent
print('[测试] 短模型引用、声明顺序默认值、provider 迁移、URL 环境设置；只注入实验引用的模型并清除旧受管模型，保留 MCP。无容器和模型请求。', flush=True)
result = exercise(SCENE / 'output/work')
(SCENE / 'output/result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
print('[通过] 默认模型 direct；实际执行默认 think。未引用模型和 provider 未被注入；重复配置幂等，运行内目录快照稳定。', flush=True)
