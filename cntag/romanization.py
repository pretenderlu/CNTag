"""Offline Chinese music romanization helpers:
1. Curated alias map for popular Chinese artists (English / HK / TW spellings → Chinese).
2. Wade-Giles → Hanyu Pinyin normalization for older TW/HK releases.
3. Lightweight Cantonese Jyutping / HK-style romanization matcher for Cantopop.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from functools import lru_cache

from pypinyin import lazy_pinyin
from zhconv import convert as _zh_convert

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")
_PAREN_RE = re.compile(r"\s*[\(\[（【][^\)\]）】]*[\)\]）】]\s*")
_TOKEN_RE = re.compile(r"[a-z]+(?:['’][a-z]+)?", re.IGNORECASE)


def _key(s: str) -> str:
    return _NON_ALNUM_RE.sub("", (s or "").casefold())


# ---------------------------------------------------------------------------
# 1. Offline Chinese artist alias dictionary (normalized English/romanized → 简体中文)
# ---------------------------------------------------------------------------

_RAW_ARTIST_ALIASES: dict[str, str] = {
    # Taiwan / Mandopop classics & mainstream
    "jay chou": "周杰伦",
    "chou chieh lun": "周杰伦",
    "jolin tsai": "蔡依林",
    "tsai i lin": "蔡依林",
    "jj lin": "林俊杰",
    "wayne lim": "林俊杰",
    "lin chun chieh": "林俊杰",
    "teresa teng": "邓丽君",
    "teng li chun": "邓丽君",
    "mayday": "五月天",
    "sodagreen": "苏打绿",
    "oaeen": "鱼丁糸",
    "a mei": "张惠妹",
    "amei": "张惠妹",
    "chang hui mei": "张惠妹",
    "amit": "阿密特",
    "leehom wang": "王力宏",
    "wang leehom": "王力宏",
    "david tao": "陶喆",
    "tao che": "陶喆",
    "cheer chen": "陈绮贞",
    "hebe tien": "田馥甄",
    "selina jen": "任家萱",
    "ella chen": "陈嘉桦",
    "jonathan lee": "李宗盛",
    "emil chau": "周华健",
    "wakin chau": "周华健",
    "lo ta yu": "罗大佑",
    "jeff chang": "张信哲",
    "richie jen": "任贤齐",
    "richie ren": "任贤齐",
    "yoga lin": "林宥嘉",
    "jam hsiao": "萧敬腾",
    "eric chou": "周兴哲",
    "crowd lu": "卢广仲",
    "waa wei": "魏如萱",
    "deserts chang": "张悬",
    "anpu": "安溥",
    "wu bai": "伍佰",
    "wu bai china blue": "伍佰",
    "fish leong": "梁静茹",
    "jasmine leong": "梁静茹",
    "stefanie sun": "孙燕姿",
    "yanzi": "孙燕姿",
    "tanya chua": "蔡健雅",
    "cyndi wang": "王心凌",
    "rainie yang": "杨丞琳",
    "angela chang": "张韶涵",
    "elva hsiao": "萧亚轩",
    "show lo": "罗志祥",
    "show luo": "罗志祥",
    "will pan": "潘玮柏",
    "wilber pan": "潘玮柏",
    "kenji wu": "吴克群",
    "a lin": "黄丽玲",
    "alin": "黄丽玲",
    "lala hsu": "徐佳莹",
    "lala xu": "徐佳莹",
    "eve ai": "艾怡良",
    "wei bird": "韦礼安",
    "william wei": "韦礼安",
    "nick chou": "周汤豪",
    "bii": "毕书尽",
    "f i r": "飞儿乐团",
    "power station": "动力火车",
    "chyi yu": "齐豫",
    "chyi chin": "齐秦",
    "tsai chin": "蔡琴",
    "fei yu ching": "费玉清",
    "su rui": "苏芮",
    "julie sue": "苏芮",
    "pan yue yun": "潘越云",
    "michelle pan": "潘越云",
    "sarah chen": "陈淑桦",
    "dave wang": "王杰",
    "dave wong": "王杰",
    "sky wu": "伍思凯",
    "phil chang": "张宇",
    "harlem yu": "庾澄庆",
    "bobby chen": "陈升",
    "chang chen yue": "张震岳",
    "ayal komod": "张震岳",
    "mc hotdog": "热狗",
    "soft lipa": "蛋堡",
    "sunset rollercoaster": "落日飞车",
    "no party for cao dong": "草东没有派对",
    "accusefive": "告五人",
    "eggplantegg": "茄子蛋",
    "fire ex": "灭火器",
    "elephant gym": "大象体操",
    "peggy hsu": "许哲佩",
    "joanna wang": "王若琳",
    "amber kuo": "郭采洁",
    "claire kuo": "郭静",
    "christine fan": "范玮琪",
    "mavis fan": "范晓萱",
    "rene liu": "刘若英",
    "tarcy su": "苏慧伦",
    "valen hsu": "许茹芸",
    "winnie hsin": "辛晓琪",
    "shunza": "顺子",
    "coco lee": "李玟",
    "nicky lee": "李玖哲",
    "stanley huang": "黄立行",
    "jeffrey huang": "黄立成",
    "vanness wu": "吴建豪",
    "jerry yan": "言承旭",
    "vic chou": "周渝民",
    "ken chu": "朱孝天",
    "chao chuan": "赵传",
    "angus tung": "童安格",
    "tom chang": "张雨生",
    "chang yu sheng": "张雨生",
    "steve chou": "周传雄",
    "xiao gang": "周传雄",
    "michael wong": "光良",
    "guang liang": "光良",
    "victor wong": "品冠",
    "penny tai": "戴佩妮",
    "nicholas teo": "张栋梁",
    "kit chan": "陈洁仪",
    "mavis hee": "许美静",
    "a do": "阿杜",
    "namewee": "黄明志",
    "gary chaw": "曹格",
    "sam lee": "李圣杰",
    "ding dang": "丁当",
    "della": "丁当",
    "jia jia": "家家",
    "sandee chan": "陈珊妮",
    "yisa yu": "郁可唯",
    "evan yo": "蔡旻佑",
    "kimberley chen": "陈芳语",
    "julia wu": "吴卓源",
    "cosmos people": "宇宙人",
    "mixer": "麋先生",
    "pa pun band": "怕胖团",
    "goodband": "好乐团",
    "sweet john": "甜约翰",
    "icyball": "冰球乐团",
    "mango jump": "芒果酱",
    # Hong Kong / Cantopop
    "eason chan": "陈奕迅",
    "jacky cheung": "张学友",
    "chang hsueh you": "张学友",
    "andy lau": "刘德华",
    "leslie cheung": "张国荣",
    "faye wong": "王菲",
    "shirley wong": "王菲",
    "anita mui": "梅艳芳",
    "alan tam": "谭咏麟",
    "danny chan": "陈百强",
    "george lam": "林子祥",
    "sally yeh": "叶蒨文",
    "sally yip": "叶蒨文",
    "priscilla chan": "陈慧娴",
    "sandy lam": "林忆莲",
    "sam hui": "许冠杰",
    "samuel hui": "许冠杰",
    "roman tam": "罗文",
    "hacken lee": "李克勤",
    "leon lai": "黎明",
    "aaron kwok": "郭富城",
    "leo ku": "古巨基",
    "miriam yeung": "杨千嬅",
    "joey yung": "容祖儿",
    "sammi cheng": "郑秀文",
    "kelly chen": "陈慧琳",
    "gigi leung": "梁咏琪",
    "karen mok": "莫文蔚",
    "hins cheung": "张敬轩",
    "khalil fong": "方大同",
    "g e m": "邓紫棋",
    "gem": "邓紫棋",
    "gloria tang": "邓紫棋",
    "kay tse": "谢安琪",
    "ivana wong": "王菀之",
    "fiona sit": "薛凯琪",
    "janice vidal": "卫兰",
    "jill vidal": "卫诗",
    "pakho chau": "周柏豪",
    "alfred hui": "许廷铿",
    "terence lam": "林家谦",
    "mc cheung": "张天赋",
    "jer lau": "柳应廷",
    "keung to": "姜涛",
    "anson lo": "卢瀚霆",
    "ian chan": "陈卓贤",
    "edan lui": "吕爵安",
    "tat ming pair": "达明一派",
    "anthony wong": "黄耀明",
    "grasshopper": "草蜢",
    "shirley kwan": "关淑怡",
    "cass phang": "彭羚",
    "vivian chow": "周慧敏",
    "andy hui": "许志安",
    "edmond leung": "梁汉文",
    "jordan chan": "陈小春",
    "ekin cheng": "郑伊健",
    "nicholas tse": "谢霆锋",
    "ronald cheng": "郑中基",
    "william so": "苏永康",
    "lowell lo": "卢冠廷",
    "paula tsui": "徐小凤",
    "frances yip": "叶丽仪",
    "jenny tseng": "甄妮",
    "liza wang": "汪明荃",
    "adam cheng": "郑少秋",
    "michael kwan": "关正杰",
    "kenny bee": "钟镇涛",
    "paul wong": "黄贯中",
    "wong ka kui": "黄家驹",
    "steve wong": "黄家强",
    "yip sai wing": "叶世荣",
    "on chan": "陈健安",
    "phil lam": "林奕匡",
    "jason chan": "陈柏宇",
    "hubert wu": "胡鸿钧",
    "jay fung": "冯允谦",
    "panther chan": "陈蕾",
    "nancy kwai": "归绰峣",
    "jace chan": "陈凯咏",
    "shiga lin": "连诗雅",
    "janice man": "文咏珊",
    "charlene choi": "蔡卓妍",
    "gillian chung": "钟欣潼",
    "stephy tang": "邓丽欣",
    "kary ng": "吴雨霏",
    "justin lo": "侧田",
    "jun kung": "恭硕良",
    "endy chow": "周国贤",
    "emily lau": "刘美君",
    "prudence liew": "刘美君",
    "elisa chan": "陈洁灵",
    "teresa carpio": "杜丽莎",
    "deanie ip": "叶德娴",
    "susanna kwan": "关菊英",
    "emme wong": "黄伊汶",
    "candy lo": "卢巧音",
    "juno mak": "麦浚龙",
    "denise ho": "何韵诗",
    "eman lam": "林二汶",
    "ellen loo": "卢凯彤",
    # Mainland China
    "cui jian": "崔健",
    "dou wei": "窦唯",
    "xu wei": "许巍",
    "pu shu": "朴树",
    "wang feng": "汪峰",
    "li jian": "李健",
    "mao buyi": "毛不易",
    "joker xue": "薛之谦",
    "li ronghao": "李荣浩",
    "hua chenyu": "华晨宇",
    "zhou shen": "周深",
    "charlie zhou": "周深",
    "silence wang": "汪苏泷",
    "wang sulong": "汪苏泷",
    "xu song": "许嵩",
    "vae": "许嵩",
    "jane zhang": "张靓颖",
    "jason zhang": "张杰",
    "chris lee": "李宇春",
    "li yuchun": "李宇春",
    "bibi zhou": "周笔畅",
    "han hong": "韩红",
    "na ying": "那英",
    "liu huan": "刘欢",
    "sun nan": "孙楠",
    "yu quan": "羽泉",
    "phoenix legend": "凤凰传奇",
    "omnipotent youth society": "万能青年旅店",
    "second hand rose": "二手玫瑰",
    "new pants": "新裤子",
    "hedgehog": "刺猬",
    "re tros": "重塑雕像的权利",
    "escape plan": "逃跑计划",
    "miserable faith": "痛仰",
    "tang dynasty": "唐朝",
    "black panther": "黑豹",
    "zhao lei": "赵雷",
    "song dongye": "宋冬野",
    "chen li": "陈粒",
    "fangdong de mao": "房东的猫",
    "tia ray": "袁娅维",
    "sa dingding": "萨顶顶",
    "dadawa": "朱哲琴",
    "wanting qu": "曲婉婷",
    "lexie liu": "刘柏辛",
    "higher brothers": "更高兄弟",
    "laying": "张艺兴",
    "lay zhang": "张艺兴",
    "jackson wang": "王嘉尔",
    "kris wu": "吴亦凡",
    "luhan": "鹿晗",
    "tao": "黄子韬",
    "cai xukun": "蔡徐坤",
    "kun": "蔡徐坤",
    "karry wang": "王俊凯",
    "roy wang": "王源",
    "jackson yee": "易烊千玺",
    "laure shang": "尚雯婕",
    "tan weiwei": "谭维维",
    "sitar tan": "谭维维",
    "zhang bichen": "张碧晨",
    "diamond zhang": "张碧晨",
    "kelly yu": "于文文",
    "eric zhou": "周兴哲",
    "hu yanbin": "胡彦斌",
    "tiger hu": "胡彦斌",
    "yang kun": "杨坤",
    "wang xiaokun": "王啸坤",
    "zheng jun": "郑钧",
    "zhang chu": "张楚",
    "he yong": "何勇",
    "xie tianxiao": "谢天笑",
    "liang bo": "梁博",
    "guo ding": "郭顶",
    "li zhi": "李志",
    "ma di": "马頔",
    "yao shisan": "尧十三",
    "wan xiaoli": "万晓利",
    "zhou yunpeng": "周云蓬",
    "zhang weiwei": "张玮玮",
    "hao yun": "郝云",
    "da zhangwei": "大张伟",
    "wowkie zhang": "大张伟",
    "huang ling": "黄龄",
    "huo zun": "霍尊",
    "henry lau": "刘宪华",
    "curley g": "希林娜依·高",
    "shan yichun": "单依纯",
    "liu yuning": "刘宇宁",
    "ren ran": "任然",
    "cheng huan": "承桓",
    "yang zongwei": "杨宗纬",
    "aska yang": "杨宗纬",
    "victor ma": "马伯骞",
    "va va": "毛衍七",
}

ARTIST_ALIASES: dict[str, str] = {_key(k): v for k, v in _RAW_ARTIST_ALIASES.items()}


def lookup_artist_alias(name: str, simplified: bool = True) -> str | None:
    """Resolve a known English / romanized Chinese artist name offline."""
    raw = (name or "").strip()
    if not raw:
        return None
    cleaned = _PAREN_RE.sub(" ", raw).strip()
    candidates = [cleaned]
    # Support "Last, First" ordering (e.g. "Chou, Jay", "Teng, Teresa").
    if "," in cleaned:
        parts = [p.strip() for p in cleaned.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            candidates.append(f"{parts[1]} {parts[0]}")
    for cand in candidates:
        hit = ARTIST_ALIASES.get(_key(cand))
        if hit:
            return _zh_convert(hit, "zh-hans") if simplified else hit
    return None


# ---------------------------------------------------------------------------
# 2. Wade-Giles → Hanyu Pinyin normalization
# ---------------------------------------------------------------------------

_WG_EXACT: dict[str, str] = {
    # Aspirated (with apostrophe)
    "ch'a": "cha", "ch'ai": "chai", "ch'an": "chan", "ch'ang": "chang",
    "ch'ao": "chao", "ch'e": "che", "ch'en": "chen", "ch'eng": "cheng",
    "ch'i": "qi", "ch'ia": "qia", "ch'iang": "qiang", "ch'iao": "qiao",
    "ch'ieh": "qie", "ch'ien": "qian", "ch'ih": "chi", "ch'in": "qin",
    "ch'ing": "qing", "ch'iu": "qiu", "ch'iung": "qiong", "ch'o": "chuo",
    "ch'ou": "chou", "ch'u": "chu", "ch'ua": "chua", "ch'uai": "chuai",
    "ch'uan": "chuan", "ch'uang": "chuang", "ch'ui": "chui", "ch'un": "chun",
    "ch'ung": "chong", "ch'ueh": "que",
    "k'a": "ka", "k'ai": "kai", "k'an": "kan", "k'ang": "kang", "k'ao": "kao",
    "k'e": "ke", "k'en": "ken", "k'eng": "keng", "k'o": "ke", "k'ou": "kou",
    "k'u": "ku", "k'ua": "kua", "k'uai": "kuai", "k'uan": "kuan",
    "k'uang": "kuang", "k'uei": "kui", "k'un": "kun", "k'ung": "kong",
    "k'uo": "kuo",
    "p'a": "pa", "p'ai": "pai", "p'an": "pan", "p'ang": "pang", "p'ao": "pao",
    "p'ei": "pei", "p'en": "pen", "p'eng": "peng", "p'i": "pi", "p'iao": "piao",
    "p'ieh": "pie", "p'ien": "pian", "p'in": "pin", "p'ing": "ping",
    "p'o": "po", "p'ou": "pou", "p'u": "pu",
    "t'a": "ta", "t'ai": "tai", "t'an": "tan", "t'ang": "tang", "t'ao": "tao",
    "t'e": "te", "t'eng": "teng", "t'i": "ti", "t'iao": "tiao", "t'ieh": "tie",
    "t'ien": "tian", "t'ing": "ting", "t'o": "tuo", "t'ou": "tou", "t'u": "tu",
    "t'uan": "tuan", "t'ui": "tui", "t'un": "tun", "t'ung": "tong",
    "ts'a": "ca", "ts'ai": "cai", "ts'an": "can", "ts'ang": "cang",
    "ts'ao": "cao", "ts'e": "ce", "ts'en": "cen", "ts'eng": "ceng",
    "ts'o": "cuo", "ts'ou": "cou", "ts'u": "cu", "ts'uan": "cuan",
    "ts'ui": "cui", "ts'un": "cun", "ts'ung": "cong", "tz'u": "ci",
    # Unaspirated / common apostrophe-dropped TW/HK forms
    "cha": "zha", "chai": "zhai", "chan": "zhan", "chang": "zhang",
    "chao": "zhao", "che": "zhe", "chen": "zhen", "cheng": "zheng",
    "chi": "ji", "chia": "jia", "chiang": "jiang", "chiao": "jiao",
    "chieh": "jie", "chien": "jian", "chih": "zhi", "chin": "jin",
    "ching": "jing", "chiu": "jiu", "chiung": "jiong", "cho": "zhuo",
    "chou": "zhou", "chu": "zhu", "chua": "zhua", "chuai": "zhuai",
    "chuan": "zhuan", "chuang": "zhuang", "chui": "zhui", "chun": "jun",
    "chung": "zhong", "chueh": "jue",
    "erh": "er",
    "hsi": "xi", "hsia": "xia", "hsiang": "xiang", "hsiao": "xiao",
    "hsieh": "xie", "hsien": "xian", "hsin": "xin", "hsing": "xing",
    "hsiu": "xiu", "hsiung": "xiong", "hsu": "xu", "hsuan": "xuan",
    "hsueh": "xue", "hsun": "xun",
    "jan": "ran", "jang": "rang", "jao": "rao", "je": "re", "jen": "ren",
    "jeng": "reng", "jih": "ri", "jo": "ruo", "jou": "rou", "ju": "ru",
    "juan": "ruan", "jui": "rui", "jun": "run", "jung": "rong",
    "ka": "ga", "kai": "gai", "kan": "gan", "kang": "gang", "kao": "gao",
    "ke": "ge", "ken": "gen", "keng": "geng", "ko": "ge", "kou": "gou",
    "ku": "gu", "kua": "gua", "kuai": "guai", "kuan": "guan", "kuang": "guang",
    "kuei": "gui", "kun": "gun", "kung": "gong", "kuo": "guo",
    "lieh": "lie", "lien": "lian", "lueh": "lue", "lung": "long",
    "mieh": "mie", "mien": "mian", "nieh": "nie", "nien": "nian", "nung": "nong",
    "pa": "ba", "pai": "bai", "pan": "ban", "pang": "bang", "pao": "bao",
    "pei": "bei", "pen": "ben", "peng": "beng", "pi": "bi", "piao": "biao",
    "pieh": "bie", "pien": "bian", "pin": "bin", "ping": "bing",
    "po": "bo", "pu": "bu",
    "shih": "shi", "ssu": "si", "szu": "si", "sung": "song",
    "ta": "da", "tai": "dai", "tan": "dan", "tang": "dang", "tao": "dao",
    "te": "de", "teng": "deng", "ti": "di", "tiao": "diao", "tieh": "die",
    "tien": "dian", "ting": "ding", "to": "duo", "tou": "dou", "tu": "du",
    "tuan": "duan", "tui": "dui", "tun": "dun", "tung": "dong",
    "tsa": "za", "tsai": "cai", "tsan": "zan", "tsang": "zang", "tsao": "zao",
    "tse": "ze", "tsen": "zen", "tseng": "zeng", "tso": "zuo", "tsou": "zou",
    "tsu": "zu", "tsuan": "zuan", "tsui": "zui", "tsun": "zun", "tsung": "zong",
    "tzu": "zi",
    "yeh": "ye", "yen": "yan", "yueh": "yue", "yung": "yong",
}


def wade_giles_to_pinyin(text: str) -> str:
    """Convert Wade-Giles / older TW romanization into compact Hanyu Pinyin.
    Returns empty string if no Wade-Giles syllable was recognized."""
    if not text:
        return ""
    tokens = _TOKEN_RE.findall(text.lower().replace("’", "'"))
    if not tokens:
        return ""
    converted = []
    changed = False
    for tok in tokens:
        mapped = _WG_EXACT.get(tok)
        if mapped and mapped != tok.replace("'", ""):
            converted.append(mapped)
            changed = True
        else:
            converted.append(tok.replace("'", ""))
    return "".join(converted) if changed else ""


# ---------------------------------------------------------------------------
# 3. Lightweight Cantonese Jyutping / HK romanization matching
# ---------------------------------------------------------------------------

# High-frequency Cantopop title characters (Simplified Chinese → Jyutping)
_CANTO_CHARS: dict[str, str] = {
    "一": "jat", "二": "ji", "三": "saam", "四": "sei", "五": "ng", "六": "luk",
    "七": "cat", "八": "baat", "九": "gau", "十": "sap", "百": "baak", "千": "cin",
    "万": "maan", "零": "ling", "半": "bun", "双": "soeng", "单": "daan", "全": "cyun",
    "我": "ngo", "你": "nei", "他": "taa", "她": "taa", "它": "taa", "谁": "seoi",
    "自": "zi", "己": "gei", "人": "jan", "们": "mun", "男": "naam", "女": "neoi",
    "孩": "haai", "子": "zi", "少": "siu", "老": "lou", "友": "jau", "朋": "pang",
    "伴": "bun", "侣": "leoi", "王": "wong", "公": "gung", "主": "zyu", "兄": "hing",
    "妹": "mui", "姐": "ze", "弟": "dai", "亲": "can", "客": "haak", "神": "san",
    "仙": "sin", "鬼": "gwai", "魔": "mo", "英": "jing", "雄": "hung", "侠": "haap",
    "爱": "ngoi", "情": "cing", "心": "sam", "恋": "lyun", "思": "si", "念": "nim",
    "想": "soeng", "忘": "mong", "记": "gei", "忆": "jik", "梦": "mung", "醒": "sing",
    "醉": "zeoi", "痴": "ci", "傻": "so", "疯": "fung", "狂": "kwong", "痛": "tung",
    "伤": "soeng", "悲": "bei", "喜": "hei", "欢": "fun", "笑": "siu", "哭": "huk",
    "泪": "leoi", "叹": "taan", "恨": "han", "怨": "jyun", "悔": "fui", "惜": "sik",
    "怜": "lin", "怕": "paa", "愁": "sau", "孤": "gu", "独": "duk", "寂": "zik",
    "寞": "mok", "吻": "man", "抱": "pou", "拥": "jung", "等": "dang", "待": "doi",
    "追": "zeoi", "逃": "tou", "走": "zau", "留": "lau", "离": "lei", "别": "bit",
    "散": "saan", "聚": "zeoi", "遇": "jyu", "逢": "fung", "见": "gin", "望": "mong",
    "看": "hon", "听": "ting", "说": "syut", "讲": "gong", "问": "man", "答": "daap",
    "唱": "coeng", "弹": "taan", "跳": "tiu", "舞": "mou", "飞": "fei", "飘": "piu",
    "落": "lok", "起": "hei", "来": "loi", "去": "heoi", "回": "wui", "归": "gwai",
    "过": "gwo", "经": "ging", "曾": "cang", "再": "zoi", "仍": "jing", "还": "waan",
    "不": "bat", "无": "mou", "没": "mut", "非": "fei", "未": "mei", "莫": "mok",
    "唔": "m", "有": "jau", "在": "zoi", "是": "si", "为": "wai",
    "与": "jyu", "和": "wo", "同": "tung", "共": "gung", "跟": "gan", "给": "kap",
    "对": "deoi", "错": "co", "真": "zan", "假": "gaa", "好": "hou", "坏": "waai",
    "美": "mei", "丽": "lai", "帅": "seoi", "酷": "huk", "甜": "tim", "苦": "fu",
    "酸": "syun", "冷": "laang", "暖": "nyun", "热": "jit", "温": "wan", "柔": "jau",
    "清": "cing", "静": "zing", "暗": "am", "明": "ming", "亮": "loeng", "黑": "haak",
    "白": "baak", "红": "hung", "蓝": "laam", "绿": "luk", "黄": "wong", "紫": "zi",
    "灰": "fui", "金": "gam", "银": "ngan", "彩": "coi", "色": "sik", "光": "gwong",
    "辉": "fai", "灿": "caan", "烂": "laan", "耀": "jiu", "闪": "sim", "影": "jing",
    "天": "tin", "地": "dei", "空": "hung", "海": "hoi", "阔": "fut", "山": "saan",
    "河": "ho", "江": "gong", "湖": "wu", "水": "seoi", "冰": "bing", "火": "fo",
    "风": "fung", "雨": "jyu", "雪": "syut", "云": "wan", "雾": "mou", "烟": "jin",
    "星": "sing", "月": "jyut", "日": "jat", "阳": "joeng", "夕": "zik", "晨": "san",
    "夜": "je", "晚": "maan", "早": "zou", "午": "ng", "春": "ceon", "夏": "haa",
    "秋": "cau", "冬": "dung", "年": "nin", "岁": "seoi", "时": "si", "分": "fan",
    "秒": "miu", "今": "gam", "昨": "zok", "世": "sai", "界": "gaai", "间": "gaan",
    "生": "sang", "死": "sei", "命": "ming", "运": "wan", "缘": "jyun", "份": "fan",
    "花": "faa", "草": "cou", "树": "syu", "叶": "jip", "林": "lam", "森": "sam",
    "樱": "jing", "玫": "mui", "瑰": "gwai", "梅": "mui", "兰": "laan", "莲": "lin",
    "荷": "ho", "枫": "fung", "柳": "lau", "桃": "tou", "李": "lei", "葡": "pou",
    "萄": "tou", "香": "hoeng", "茶": "caa", "酒": "zau", "糖": "tong", "蜜": "mat",
    "毒": "duk", "药": "joek", "蝶": "dip", "鸟": "niu", "鱼": "jyu", "龙": "lung",
    "凤": "fung", "狼": "long", "马": "maa", "猫": "maau", "狗": "gau", "狮": "si",
    "城": "sing", "市": "si", "街": "gaai", "道": "dou", "路": "lou", "桥": "kiu",
    "站": "zaam", "车": "ce", "船": "syun", "机": "gei", "门": "mun", "窗": "coeng",
    "墙": "coeng", "楼": "lau", "台": "toi", "馆": "gun", "厅": "teng", "堂": "tong",
    "家": "gaa", "乡": "hoeng", "国": "gwok", "港": "gong", "岛": "dou", "滩": "taan",
    "岸": "ngon", "灯": "dang", "镜": "geng", "床": "cong", "衣": "ji", "纱": "saa",
    "鞋": "haai", "剑": "gim", "刀": "dou", "枪": "coeng", "钟": "zung", "琴": "kam",
    "歌": "go", "曲": "kuk", "词": "ci", "诗": "si", "画": "waa", "书": "syu",
    "信": "seon", "话": "waa", "语": "jyu", "声": "sing", "音": "jam", "调": "diu",
    "的": "dik", "之": "zi", "了": "liu", "着": "zoek", "吧": "baa", "啊": "aa",
    "呢": "ne", "吗": "maa", "呀": "jaa", "么": "mo", "什": "sam", "何": "ho",
    "哪": "naa", "怎": "zam", "每": "mui", "只": "zi", "就": "zau", "都": "dou",
    "也": "jaa", "又": "jau", "才": "coi", "却": "koek", "但": "daan", "如": "jyu",
    "若": "joek", "像": "zoeng", "似": "ci", "比": "bei", "更": "gang", "最": "zeoi",
    "太": "taai", "很": "han", "极": "gik", "绝": "zyut", "永": "wing", "恒": "hang",
    "远": "jyun", "近": "gan", "长": "coeng", "短": "dyun", "高": "gou", "低": "dai",
    "大": "daai", "小": "siu", "多": "do", "满": "mun", "深": "sam", "浅": "cin",
    "新": "san", "旧": "gau", "初": "co", "终": "zung", "前": "cin", "后": "hau",
    "左": "zo", "右": "jau", "上": "soeng", "下": "haa", "东": "dung", "南": "naam",
    "西": "sai", "北": "bak", "中": "zung", "外": "ngoi", "内": "noi", "里": "leoi",
    "边": "bin", "角": "gok", "点": "dim", "线": "sin", "面": "min", "头": "tau",
    "手": "sau", "眼": "ngaan", "眉": "mei", "唇": "seon", "脸": "lim", "背": "bui",
    "血": "hyut", "骨": "gwat", "气": "hei", "力": "lik", "魂": "wan", "灵": "ling",
    "浮": "fau", "夸": "kwaa", "富": "fu", "士": "si", "陀": "to", "轮": "leon",
    "成": "sing", "熟": "suk", "损": "syun", "佳": "gaai", "往": "wong", "事": "si",
    "帖": "tip", "断": "dyun", "余": "jyu", "震": "zan", "祈": "kei", "祷": "tou",
    "可": "ho", "瓶": "ping", "座": "zo", "丁": "ding", "目": "muk", "必": "bit",
    "杀": "saat", "技": "gei", "诚": "sing", "唯": "wai", "取": "ceoi", "替": "tai",
    "身": "san", "默": "mak", "契": "kai", "泥": "nai", "继": "gai", "续": "zuk",
    "怪": "gwaai", "沉": "cam", "倩": "sin", "幽": "jau", "当": "dong", "奔": "ban",
    "向": "hoeng", "阙": "kyut", "偏": "pin", "恩": "jan", "涟": "lin", "漪": "ji",
    "易": "ji", "些": "se", "饿": "ngo", "传": "cyun", "遥": "jiu", "浓": "nung",
    "网": "mong", "理": "lei", "由": "jau", "割": "got", "意": "ji", "练": "lin",
    "习": "zaap", "笨": "ban", "迷": "mai", "护": "wu", "使": "si", "者": "ze",
    "会": "wui", "演": "jin", "奏": "zau", "合": "hap", "久": "gau", "婚": "fan",
    "释": "sik", "硬": "ngaang", "儿": "ji", "强": "koeng", "需": "seoi", "要": "jiu",
    "选": "syun", "择": "zaak", "祝": "zuk", "福": "fuk", "潇": "siu", "洒": "saa",
    "出": "ceot", "幻": "waan", "铁": "tit", "丹": "daan", "始": "ci", "沧": "cong",
    "顺": "seon", "逆": "jik", "节": "zit", "难": "naan", "得": "dak", "受": "sau",
    "执": "zap", "豆": "dau", "偿": "soeng", "约": "joek", "定": "ding", "暧": "oi",
    "昧": "mui", "邮": "jau", "差": "caai", "旋": "syun", "木": "muk", "奇": "kei",
    "匆": "cung", "战": "zin", "涌": "jung", "开": "hoi", "到": "dou", "流": "lau",
    "愿": "jyun", "犹": "jau", "豫": "jyu", "轨": "gwai", "迹": "zik", "阿": "aa",
    "拉": "laai", "伯": "baak", "郎": "long", "闯": "cong", "荡": "dong", "班": "baan",
    "限": "haan", "逝": "sai", "尘": "can", "涯": "ngaai", "荒": "fong", "枯": "fu",
    "石": "sek", "盟": "mang", "誓": "sai", "重": "cung", "朝": "ziu", "暮": "mou",
    "滴": "dik", "丝": "si", "缕": "leoi", "言": "jin", "载": "zoi", "霄": "siu",
    "方": "fong", "季": "gwai", "切": "cai", "打": "daa", "罗": "lo", "勒": "lak",
    "艳": "jim", "野": "je", "娇": "giu", "志": "zi",
}


@lru_cache(maxsize=32768)
def to_cantonese_jyutping(text: str) -> tuple[str, float]:
    """Convert Chinese text to compact Jyutping plus coverage ratio (0.0–1.0)
    of CJK characters found in the Cantonese table."""
    if not text:
        return "", 0.0
    simp = _zh_convert(text, "zh-hans")
    out: list[str] = []
    cjk_total = 0
    cjk_hits = 0
    for ch in simp:
        if "\u4e00" <= ch <= "\u9fff":
            cjk_total += 1
            jp = _CANTO_CHARS.get(ch)
            if jp:
                cjk_hits += 1
                out.append(jp)
            else:
                out.append("".join(lazy_pinyin(ch)))
        elif ch.isascii() and ch.isalnum():
            out.append(ch.lower())
    if not cjk_total:
        return "", 0.0
    return _key("".join(out)), cjk_hits / cjk_total


def _hk_fold(s: str) -> str:
    """Fold common HK informal romanization variants onto Jyutping-like tokens."""
    s = _key(s)
    if not s:
        return ""
    replacements = (
        ("jyut", "yut"),
        ("yuet", "yut"),
        ("seoi", "sui"),
        ("ceoi", "cui"),
        ("zeoi", "jui"),
        ("leoi", "lui"),
        ("neoi", "nui"),
        ("heoi", "hui"),
        ("keoi", "kui"),
        ("gwong", "gwang"),
        ("kwong", "kwang"),
        ("kwaa", "kwa"),
        ("gwaa", "gwa"),
        ("ngoi", "oi"),
        ("ngaan", "aan"),
        ("aa", "a"),
        ("ch", "c"),
        ("ts", "c"),
        ("kw", "gw"),
        ("z", "j"),
        ("eo", "u"),
        ("oe", "eu"),
    )
    for old, new in replacements:
        s = s.replace(old, new)
    return s


def cantonese_match_score(user_query: str, candidate_name: str) -> float:
    """Similarity between a Cantonese-romanized query and a Chinese candidate."""
    user_norm = _key(user_query)
    if not user_norm or len(user_norm) < 3:
        return 0.0
    jp, coverage = to_cantonese_jyutping(candidate_name)
    if not jp or coverage < 0.5:
        return 0.0
    if user_norm == jp:
        return 1.0
    if len(user_norm) >= 4 and len(jp) >= 4 and (user_norm in jp or jp in user_norm):
        return 0.92
    u_fold = _hk_fold(user_norm)
    c_fold = _hk_fold(jp)
    if u_fold and c_fold:
        if u_fold == c_fold:
            return 0.95
        if len(u_fold) >= 4 and len(c_fold) >= 4 and (u_fold in c_fold or c_fold in u_fold):
            return 0.88
    raw_ratio = SequenceMatcher(None, user_norm, jp).ratio()
    fold_ratio = SequenceMatcher(None, u_fold, c_fold).ratio() if (u_fold and c_fold) else 0.0
    return max(raw_ratio, fold_ratio * 0.96)
