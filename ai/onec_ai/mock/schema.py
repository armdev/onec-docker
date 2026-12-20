"""The part of 1C:Бухгалтерия предприятия the mock publishes over OData, with initial data."""

from __future__ import annotations

from typing import Any

S, G, B, D, T = "Edm.String", "Edm.Guid", "Edm.Boolean", "Edm.Double", "Edm.DateTime"

CATALOG_FIELDS = {
    "Ref_Key": G,
    "DataVersion": S,
    "DeletionMark": B,
    "Code": S,
    "Description": S,
    "Predefined": B,
    "PredefinedDataName": S,
}
DOCUMENT_FIELDS = {
    "Ref_Key": G,
    "DataVersion": S,
    "DeletionMark": B,
    "Number": S,
    "Date": T,
    "Posted": B,
}

GOODS_ROW = {
    "LineNumber": S,
    "Номенклатура_Key": G,
    "Количество": D,
    "Цена": D,
    "Сумма": D,
    "СтавкаНДС": S,
    "СуммаНДС": D,
    "СчетУчета_Key": G,
}

# entity set -> {"fields": {...}, "tables": {table: {...}}, "functions": {...}}
ENTITIES: dict[str, dict[str, Any]] = {
    "Catalog_Организации": {
        "fields": {
            **CATALOG_FIELDS,
            "НаименованиеПолное": S,
            "ИНН": S,
            "КПП": S,
            "ЮридическоеФизическоеЛицо": S,
        }
    },
    "Catalog_Валюты": {"fields": {**CATALOG_FIELDS, "НаименованиеПолное": S}},
    "Catalog_КлассификаторЕдиницИзмерения": {
        "fields": {**CATALOG_FIELDS, "НаименованиеПолное": S}
    },
    "Catalog_ВидыНоменклатуры": {"fields": {**CATALOG_FIELDS, "Услуга": B}},
    "Catalog_Склады": {"fields": {**CATALOG_FIELDS, "ТипСклада": S}},
    "Catalog_Контрагенты": {
        "fields": {
            **CATALOG_FIELDS,
            "IsFolder": B,
            "Parent_Key": G,
            "НаименованиеПолное": S,
            "ИНН": S,
            "КПП": S,
            "ЮридическоеФизическоеЛицо": S,
            "Комментарий": S,
        }
    },
    "Catalog_ДоговорыКонтрагентов": {
        "fields": {
            **CATALOG_FIELDS,
            "Owner_Key": G,
            "Организация_Key": G,
            "ВидДоговора": S,
            "ВалютаВзаиморасчетов_Key": G,
            "Номер": S,
            "Дата": T,
        }
    },
    "Catalog_Номенклатура": {
        "fields": {
            **CATALOG_FIELDS,
            "IsFolder": B,
            "Parent_Key": G,
            "НаименованиеПолное": S,
            "Артикул": S,
            "ЕдиницаИзмерения_Key": G,
            "ВидНоменклатуры_Key": G,
            "Услуга": B,
            "СтавкаНДС": S,
            "Комментарий": S,
        }
    },
    "ChartOfAccounts_Хозрасчетный": {
        "fields": {**CATALOG_FIELDS, "Order": S, "Type": S, "OffBalance": B, "Валютный": B}
    },
    "Document_ПоступлениеТоваровУслуг": {
        "fields": {
            **DOCUMENT_FIELDS,
            "ВидОперации": S,
            "Организация_Key": G,
            "Склад_Key": G,
            "Контрагент_Key": G,
            "ДоговорКонтрагента_Key": G,
            "ВалютаДокумента_Key": G,
            "СуммаВключаетНДС": B,
            "СуммаДокумента": D,
            "СчетУчетаРасчетовСКонтрагентом_Key": G,
            "Комментарий": S,
        },
        "tables": {"Товары": GOODS_ROW},
    },
    "Document_РеализацияТоваровУслуг": {
        "fields": {
            **DOCUMENT_FIELDS,
            "ВидОперации": S,
            "Организация_Key": G,
            "Склад_Key": G,
            "Контрагент_Key": G,
            "ДоговорКонтрагента_Key": G,
            "ВалютаДокумента_Key": G,
            "СуммаВключаетНДС": B,
            "СуммаДокумента": D,
            "СчетУчетаРасчетовСКонтрагентом_Key": G,
            "Комментарий": S,
        },
        "tables": {"Товары": {**GOODS_ROW, "СчетДоходов_Key": G, "СчетРасходов_Key": G}},
    },
    "Document_ПоступлениеНаРасчетныйСчет": {
        "fields": {
            **DOCUMENT_FIELDS,
            "ВидОперации": S,
            "Организация_Key": G,
            "Контрагент_Key": G,
            "ДоговорКонтрагента_Key": G,
            "СуммаДокумента": D,
            "НазначениеПлатежа": S,
            "Комментарий": S,
        }
    },
    "Document_СписаниеСРасчетногоСчета": {
        "fields": {
            **DOCUMENT_FIELDS,
            "ВидОперации": S,
            "Организация_Key": G,
            "Контрагент_Key": G,
            "ДоговорКонтрагента_Key": G,
            "СуммаДокумента": D,
            "НазначениеПлатежа": S,
            "Комментарий": S,
        }
    },
    "AccountingRegister_Хозрасчетный": {
        "fields": {
            "Recorder": S,
            "Recorder_Type": S,
            "Period": T,
            "LineNumber": S,
            "Active": B,
            "AccountDr_Key": G,
            "AccountCr_Key": G,
            "Организация_Key": G,
            "Сумма": D,
            "Содержание": S,
        },
        "functions": {
            "Balance": {"Period": T, "Condition": S},
            "Turnovers": {"StartPeriod": T, "EndPeriod": T, "Condition": S},
            "BalanceAndTurnovers": {"StartPeriod": T, "EndPeriod": T, "Condition": S},
        },
    },
}

# code, name, type (Active, Passive, ActivePassive)
ACCOUNTS = [
    ("01.01", "Основные средства в организации", "Active"),
    ("02.01", "Амортизация основных средств", "Passive"),
    ("10.01", "Сырье и материалы", "Active"),
    ("19.03", "НДС по приобретенным материально-производственным запасам", "Active"),
    ("41.01", "Товары на складах", "Active"),
    ("44.01", "Издержки обращения в организациях, осуществляющих торговую деятельность", "Active"),
    ("50.01", "Касса организации", "Active"),
    ("51", "Расчетные счета", "Active"),
    ("60.01", "Расчеты с поставщиками и подрядчиками", "ActivePassive"),
    ("60.02", "Расчеты по авансам выданным", "ActivePassive"),
    ("62.01", "Расчеты с покупателями и заказчиками", "ActivePassive"),
    ("62.02", "Расчеты по авансам полученным", "ActivePassive"),
    ("68.02", "Налог на добавленную стоимость", "ActivePassive"),
    ("70", "Расчеты с персоналом по оплате труда", "Passive"),
    ("76.09", "Прочие расчеты с разными дебиторами и кредиторами", "ActivePassive"),
    ("80.09", "Прочий капитал", "Passive"),
    ("84.01", "Прибыль, подлежащая распределению", "ActivePassive"),
    ("90.01.1", "Выручка по деятельности с основной системой налогообложения", "Passive"),
    ("90.02.1", "Себестоимость продаж по деятельности с основной системой налогообложения", "Active"),
    ("90.03", "Налог на добавленную стоимость", "Active"),
    ("90.09", "Прибыль / убыток от продаж", "ActivePassive"),
    ("91.01", "Прочие доходы", "Passive"),
    ("91.02", "Прочие расходы", "Active"),
    ("99.01.1", "Прибыли и убытки по деятельности с основной системой налогообложения", "ActivePassive"),
]

INITIAL: dict[str, list[dict[str, Any]]] = {
    "Catalog_Организации": [
        {
            "Code": "00-000001",
            "Description": "Демо Бухгалтерия ООО",
            "НаименованиеПолное": 'Общество с ограниченной ответственностью "Демо Бухгалтерия"',
            "ИНН": "7700000001",
            "КПП": "770001001",
            "ЮридическоеФизическоеЛицо": "ЮридическоеЛицо",
        }
    ],
    "Catalog_Валюты": [
        {"Code": "643", "Description": "руб.", "НаименованиеПолное": "Российский рубль"},
        {"Code": "840", "Description": "USD", "НаименованиеПолное": "Доллар США"},
    ],
    "Catalog_КлассификаторЕдиницИзмерения": [
        {"Code": "796", "Description": "шт", "НаименованиеПолное": "Штука"},
        {"Code": "166", "Description": "кг", "НаименованиеПолное": "Килограмм"},
        {"Code": "778", "Description": "упак", "НаименованиеПолное": "Упаковка"},
    ],
    "Catalog_ВидыНоменклатуры": [
        {"Code": "000000001", "Description": "Товары", "Услуга": False},
        {"Code": "000000002", "Description": "Услуги", "Услуга": True},
    ],
    "ChartOfAccounts_Хозрасчетный": [
        {
            "Code": code,
            "Description": name,
            "Type": kind,
            "Order": code,
            "Predefined": True,
            "PredefinedDataName": "Счет" + code.replace(".", "_"),
        }
        for code, name, kind in ACCOUNTS
    ],
}
