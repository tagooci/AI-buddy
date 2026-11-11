import { ChevronRight } from 'lucide-react';

const checklist = [
  ['Познакомиться с наставником', 'Михаил · Backend'],
  ['Заполнить профиль', 'Личные данные'],
  ['Настроить рабочие инструменты', 'Jira, Git и база знаний'],
  ['Изучить процессы команды', 'Документация · 20 минут'],
  ['Подключить бенефиты', 'Библиотека и обучение'],
  ['Ознакомиться с согласиями', 'Документы · 10 минут'],
];

export function Sidebar() {
  return (
    <aside className="sidebar" aria-label="Адаптация">
      <nav className="section-tabs" aria-label="Разделы">
        <button className="section-tab selected" aria-current="page">Адаптация <span>—</span></button>
        <button className="section-tab" disabled title="Задачи пока не подключены">Задачи <span>—</span></button>
      </nav>

      <h1>Адаптация</h1>

      <section className="progress-card" aria-labelledby="progress-title">
        <div className="progress-details">
          <p id="progress-title">Прогресс адаптации</p>
          <strong>— из 6</strong>
          <div className="progress-track" aria-hidden="true" />
        </div>
        <img className="progress-art" src="/progress.png" alt="" />
      </section>

      <section className="checklist" aria-labelledby="checklist-title">
        <div className="section-heading"><h2 id="checklist-title">Чек-лист</h2></div>
        <ul className="checklist-items">
          {checklist.map(([title, detail]) => (
            <li key={title}>
              <button className="checklist-item" disabled title="Адаптация пока не подключена">
                <span className="checkbox" aria-hidden="true" />
                <span className="checklist-copy"><span>{title}</span><small>{detail}</small></span>
                <ChevronRight size={17} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      </section>
    </aside>
  );
}
