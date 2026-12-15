export default function Nav({ here }) {
  const links = [
    ["/", "Overview"],
    ["/karthik", "Karthik — full picture"],
    ["/anand", "Mr Anand — summary"],
    ["/family/1", "Family view"],
  ];
  return (
    <nav className="top">
      {links.map(([href, label]) => (
        <a key={href} href={href} className={here === href ? "on" : ""}>
          {label}
        </a>
      ))}
    </nav>
  );
}
